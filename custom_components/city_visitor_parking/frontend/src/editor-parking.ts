/** Editor schema helpers for the new-reservation Lovelace card. */
import { html, type TemplateResult } from "lit";
import type {
  CardEditorFormSchema,
  HomeAssistant,
  LocalizeTarget,
  ParkingCardEditorConfig,
  ParkingAreaStatus,
  SelectOption,
  FormSchema,
} from "./types";
import {
  BALANCE_KINDS,
  DOMAIN,
  fetchPermitEntries,
  fetchPermitParkingAreas,
  isPermitEntryDisabled,
  offersParkingAreaChoice,
} from "./helpers";
import {
  ensureTranslations,
  localize,
  getGlobalHass,
  getHassLanguage,
} from "./translations";
import { BaseCardEditor, defineElementIfMissing } from "./base";

type LocalizeFunc = (key: string, ...args: Array<string | number>) => string;

/** Builds localized field-label and helper-text resolvers for `ha-form`. */
const buildFormHelpers = (
  localizeTarget: LocalizeTarget | LocalizeFunc,
  prefix: string,
): {
  computeLabel: (schema: FormSchema) => string;
  computeHelper: (schema: FormSchema) => string;
} => {
  const resolve = (section: string, name: string): string => {
    const fieldName = name === "config_entry_id" ? "config_entry" : name;
    const key = `${prefix}.${section}.${fieldName}`;
    const result = localize(localizeTarget, key);
    return result === key ? "" : result;
  };
  return {
    computeLabel: (schema) => resolve("field", schema.name),
    computeHelper: (schema) => resolve("description", schema.name),
  };
};

/** Returns the selectable card types shown by the Lovelace card editor. */
export const buildCardTypeOptions = (
  localizeTarget: LocalizeTarget | LocalizeFunc,
  prefix: string,
): SelectOption[] => {
  const t = (key: string): string => {
    const result = localize(localizeTarget, `${prefix}.value.card_type.${key}`);
    return result === `${prefix}.value.card_type.${key}` ? "" : result;
  };
  return [
    ["custom:city-visitor-parking-card", t("new") || "New reservation card"],
    [
      "custom:city-visitor-parking-active-card",
      t("active") || "Active reservations card",
    ],
  ];
};

/** Returns the balance kind options of the card editor's balances field. */
const buildBalanceKindOptions = (
  localizeTarget: LocalizeTarget | LocalizeFunc,
  prefix: string,
): Array<{ value: string; label: string }> =>
  BALANCE_KINDS.map((kind) => {
    const key = `${prefix}.value.balance_kind.${kind}`;
    const label = localize(localizeTarget, key);
    return { value: kind, label: label === key ? kind : label };
  });

const buildCardEditorSchema = (
  cardTypeOptions: ReadonlyArray<readonly [string, string]>,
  balanceKindOptions: ReadonlyArray<{ value: string; label: string }>,
  {
    displayExpanded = false,
    defaultsExpanded = false,
    showParkingAreaToggle = false,
    defaultParkingAreaOptions = [],
  }: {
    displayExpanded?: boolean;
    defaultsExpanded?: boolean;
    showParkingAreaToggle?: boolean;
    defaultParkingAreaOptions?: ReadonlyArray<{ value: string; label: string }>;
  } = {},
): CardEditorFormSchema => [
  {
    type: "select",
    name: "type",
    default: "custom:city-visitor-parking-card",
    options: cardTypeOptions,
  },
  {
    name: "config_entry_id",
    selector: { config_entry: { integration: DOMAIN } },
    required: false,
  },
  {
    type: "expandable",
    name: "defaults",
    expanded: defaultsExpanded,
    flatten: true,
    schema: [
      ...(defaultParkingAreaOptions.length
        ? [
            {
              name: "default_parking_area_id",
              selector: {
                select: {
                  mode: "dropdown",
                  options: defaultParkingAreaOptions,
                },
              },
              required: false,
            },
          ]
        : []),
      {
        name: "default_license_plate",
        selector: { text: {} },
        required: false,
      },
    ],
  },
  {
    type: "expandable",
    name: "display_options",
    expanded: displayExpanded,
    flatten: true,
    schema: [
      { name: "title", selector: { text: {} }, required: false },
      { name: "icon", selector: { icon: {} }, required: false },
      ...(showParkingAreaToggle
        ? [
            {
              name: "show_parking_area",
              selector: { boolean: {} },
              default: true,
            },
          ]
        : []),
      { name: "show_name", selector: { boolean: {} }, default: true },
      { name: "show_favorites", selector: { boolean: {} }, default: true },
      { name: "show_start_time", selector: { boolean: {} }, default: true },
      { name: "show_end_time", selector: { boolean: {} }, default: true },
      {
        name: "balances",
        selector: {
          select: { multiple: true, mode: "list", options: balanceKindOptions },
        },
        required: false,
      },
    ],
  },
];

/** Lovelace editor element for configuring the new-reservation card. */
export class CityVisitorParkingCardEditor extends BaseCardEditor<ParkingCardEditorConfig> {
  private _parkingAreasByEntryId = new Map<
    string,
    { areas: ParkingAreaStatus[]; freeInput: boolean }
  >();
  private _parkingAreasLoading = new Set<string>();
  // Enabled permits, loaded only while no permit is configured.
  private _permitIds: string[] | null = null;
  private _permitIdsLoading = false;
  private _translationsLanguage: string | null = null;

  protected willUpdate(): void {
    if (!this.hass) return;
    const hass = this.hass as HomeAssistant;
    const language = getHassLanguage(hass) ?? navigator.language;
    if (language !== this._translationsLanguage) {
      this._translationsLanguage = language;
      void ensureTranslations(hass).then(() => this.requestUpdate());
    }
    this._ensureParkingAreas(hass);
  }

  protected render(): TemplateResult {
    if (!this.hass) return html``;
    const localizeTarget = this.hass;
    const { computeLabel, computeHelper } = buildFormHelpers(
      localizeTarget,
      "editor",
    );
    const cardTypeOptions = buildCardTypeOptions(localizeTarget, "editor");
    const entryId = this._config?.config_entry_id;
    const permit = entryId
      ? this._parkingAreasByEntryId.get(entryId)
      : undefined;
    const defaultParkingAreaOptions =
      permit && offersParkingAreaChoice(permit.areas, permit.freeInput)
        ? [
            {
              value: "",
              label: localize(
                localizeTarget,
                "editor.value.integration_default_parking_area",
              ),
            },
            ...permit.areas.map((area) => ({
              value: area.parking_area_id,
              label: area.name || area.parking_area_id,
            })),
          ]
        : [];
    const selectedArea = this._config?.default_parking_area_id;
    const displayExpanded = Boolean(
      this._config?.title ||
      this._config?.icon ||
      this._config?.show_parking_area === false ||
      this._config?.show_name === false ||
      this._config?.show_favorites === false ||
      this._config?.show_start_time === false ||
      this._config?.show_end_time === false ||
      this._config?.balances,
    );
    return html`
      <ha-form
        .hass=${this.hass}
        .data=${{
          balances: [...BALANCE_KINDS],
          ...this._config,
          ...(defaultParkingAreaOptions.length &&
          !defaultParkingAreaOptions.some(
            (option) => option.value === selectedArea,
          )
            ? { default_parking_area_id: "" }
            : {}),
        }}
        .schema=${buildCardEditorSchema(
          cardTypeOptions,
          buildBalanceKindOptions(localizeTarget, "editor"),
          {
            displayExpanded,
            defaultsExpanded: Boolean(
              selectedArea ||
              defaultParkingAreaOptions.length ||
              this._config?.default_license_plate,
            ),
            showParkingAreaToggle: this._hasParkingAreaChoice(),
            defaultParkingAreaOptions,
          },
        )}
        .computeLabel=${computeLabel}
        .computeHelper=${computeHelper}
        @value-changed=${this._handleValueChanged}
      ></ha-form>
    `;
  }

  /**
   * Leaves `balances` out of the config while every kind is selected. The form
   * shows every kind selected for a config without `balances`, which is the
   * card's default, so the default round-trips instead of being written out.
   */
  protected _handleValueChanged(ev: CustomEvent): void {
    ev.stopPropagation();
    const config = { ...(ev.detail?.value ?? {}) } as ParkingCardEditorConfig;
    if (BALANCE_KINDS.every((kind) => config.balances?.includes(kind))) {
      delete config.balances;
    }
    if (
      !config.config_entry_id ||
      config.config_entry_id !== this._config?.config_entry_id ||
      !config.default_parking_area_id
    ) {
      delete config.default_parking_area_id;
    }
    super._handleValueChanged(
      new CustomEvent("value-changed", { detail: { value: config } }),
    );
  }

  /**
   * Whether the card can offer a parking area choice: the configured permit, or,
   * without one (the card then shows a permit picker), any permit has one.
   */
  private _hasParkingAreaChoice(): boolean {
    const entryId = this._config?.config_entry_id;
    const permitIds = entryId ? [entryId] : (this._permitIds ?? []);
    return permitIds.some((id) => {
      const permit = this._parkingAreasByEntryId.get(id);
      return permit
        ? offersParkingAreaChoice(permit.areas, permit.freeInput)
        : false;
    });
  }

  /**
   * Loads the parking areas that decide which parking area settings are shown: those of the
   * configured permit, or, without one, those of every enabled permit.
   */
  private _ensureParkingAreas(hass: HomeAssistant): void {
    const entryId = this._config?.config_entry_id;
    if (entryId) {
      this._loadParkingAreas(hass, entryId);
      return;
    }
    if (this._permitIds) {
      for (const id of this._permitIds) this._loadParkingAreas(hass, id);
      return;
    }
    if (this._permitIdsLoading) return;
    this._permitIdsLoading = true;
    void fetchPermitEntries(hass)
      .then((entries) => {
        this._permitIds = entries
          .filter((entry) => !isPermitEntryDisabled(entry))
          .map((entry) => entry.entry_id);
      })
      .catch(() => {
        this._permitIds = [];
      })
      .finally(() => {
        this._permitIdsLoading = false;
        this.requestUpdate();
      });
  }

  private _loadParkingAreas(hass: HomeAssistant, entryId: string): void {
    if (
      this._parkingAreasByEntryId.has(entryId) ||
      this._parkingAreasLoading.has(entryId)
    ) {
      return;
    }
    this._parkingAreasLoading.add(entryId);
    void fetchPermitParkingAreas(hass, entryId).then((permit) => {
      this._parkingAreasByEntryId.set(entryId, permit);
      this._parkingAreasLoading.delete(entryId);
      this.requestUpdate();
    });
  }
}

defineElementIfMissing(
  "city-visitor-parking-card-editor",
  CityVisitorParkingCardEditor,
);

/** Creates the async config-form getter used by Lovelace card metadata APIs. */
export const createConfigFormGetter =
  (
    prefix: string,
    buildSchema: (
      cardTypeOptions: ReadonlyArray<readonly [string, string]>,
      target: LocalizeTarget,
    ) => CardEditorFormSchema,
  ) =>
  async (hassOrLocalize?: LocalizeTarget | LocalizeFunc) => {
    const localizeTarget: LocalizeTarget =
      hassOrLocalize && typeof hassOrLocalize !== "function"
        ? (hassOrLocalize as LocalizeTarget)
        : ((getGlobalHass<LocalizeTarget>() ??
            hassOrLocalize) as LocalizeTarget);
    await ensureTranslations(localizeTarget);
    const { computeLabel, computeHelper } = buildFormHelpers(
      localizeTarget,
      prefix,
    );
    const cardTypeOptions = buildCardTypeOptions(localizeTarget, prefix);
    return {
      schema: buildSchema(cardTypeOptions, localizeTarget),
      computeLabel,
      computeHelper,
    };
  };

/** Returns the config-form schema for the new-reservation card. */
export const getCardConfigForm = createConfigFormGetter(
  "editor",
  (cardTypeOptions, localizeTarget) =>
    buildCardEditorSchema(
      cardTypeOptions,
      buildBalanceKindOptions(localizeTarget, "editor"),
    ),
);
