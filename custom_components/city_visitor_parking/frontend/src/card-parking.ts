/** Lovelace card for creating visitor parking reservations and favorites. */
import { css, html, nothing, type TemplateResult } from "lit";
import { keyed } from "lit/directives/keyed.js";
import type {
  BalancePayload,
  DeviceEntry,
  FavoriteItem,
  FavoritesResponse,
  FavoriteSelectOption,
  FavoriteUpdateField,
  HomeAssistant,
  PermitOption,
  PaidParkingStatus,
  PaidParkingStatusResponse,
  ParkingAreaStatus,
  ParkingCardEditorConfig,
  ServiceCallResult,
  StartReservationResponse,
} from "./types";
import {
  ensureTranslations,
  getGlobalHass,
  getHassLanguage,
} from "./translations";
import {
  DOMAIN,
  RESERVATION_ENDED_EVENT,
  EMPTY_PAID_PARKING_STATUS,
  RESERVATION_STARTED_EVENT,
  WS_GET_STATUS,
  applyPaidParkingStatus,
  applyParkingAreaToStatus,
  buildFavoriteOptions,
  buildPermitOptions,
  extractEventValue,
  favoriteOptionValue,
  fetchParkingAreaStatus,
  fetchPermitEntries,
  fetchReservations,
  filterDomainDevicesForEntry,
  formatDateTimeLocal,
  getConfigEntryId,
  getFavoriteAction,
  invalidateFavoritesCache,
  isHassRunning,
  isInvalidParkingAreaError,
  normalizePlateValue,
  normalizePaidParkingStatus,
  normalizeParkingAreas,
  offersParkingAreaChoice,
  parkingAreaFreeInput,
  parseDateTimeValue,
  resolveCardParkingArea,
  resolveCardParkingAreaId,
  selectCardBalances,
  setPendingPermitDefaults,
  startedReservationMessage,
  type FavoriteAction,
} from "./helpers";
import {
  BASE_CARD_STYLES,
  renderCardHeader,
  renderFavoriteActionRow,
  renderFavoriteSelect,
  renderLoadingCard,
  renderPermitSelect,
  renderParkingAreaSelect,
  triggerProgressButtonFeedback,
} from "./ui";
import { BaseLocalizedCard, registerCustomCardWithTranslations } from "./base";
import { getCardConfigForm } from "./editor-parking";

const CARD_TYPE = "city-visitor-parking-card";
const WS_LIST_FAVORITES = "city_visitor_parking/favorites";
// Translation key of the warning for a typed parking area whose lookup failed transiently.
const PARKING_AREA_FAILED_KEY = "message.parking_area_failed";
// Minimum interval between status fetches triggered by hass updates.
const STATUS_THROTTLE_MS = 60000;
// Background polling interval for parking area status (and on page visibility restore).
// The coordinator already polls at 5–30 min; no need to fetch more often than that.
const STATUS_REFRESH_MS = 300000;

type CardConfig = ParkingCardEditorConfig & {
  device_id?: string;
};
const FAVORITE_FEEDBACK = {
  add: ["adding_favorite", "favorite_added", "favorite_add_failed"],
  update: ["updating_favorite", "favorite_updated", "favorite_update_failed"],
  remove: ["removing_favorite", "favorite_removed", "favorite_remove_failed"],
} as const;

const INPUT_VALUE_IDS = new Set([
  "licensePlate",
  "favorite",
  "startDateTime",
  "endDateTime",
]);
const CHANGE_VALUE_IDS = new Set(["startDateTime", "endDateTime"]);

/** Interactive card that starts reservations and manages favorites for one permit. */
class CityVisitorParkingNewReservationCard extends BaseLocalizedCard<CardConfig> {
  static styles = [
    BASE_CARD_STYLES,
    css`
      ha-input,
      ha-textfield,
      ha-select,
      ha-selector {
        width: 100%;
      }
      .actions {
        display: flex;
        align-items: center;
        justify-content: space-between;
      }
      .favorite-actions {
        display: flex;
        align-items: center;
        gap: var(--ha-space-2, 8px);
      }
      .favorite-actions ha-badge {
        --badge-color: var(--secondary-text-color);
      }
      .favorite-actions .balance-badge {
        --ha-font-size-xs: var(--ha-font-size-s);
      }
      .start-button {
        margin-left: auto;
      }
    `,
  ];
  _deviceId: string | null = null;
  _deviceEntryId: string | null = null;
  _deviceLoadPromise: Promise<void> | null = null;
  _deviceIdByEntryId = new Map<string, string | null>();
  _favorites: FavoriteItem[] = [];
  _favoriteOptions: FavoriteSelectOption[] = [];
  _favoriteUpdateFields: FavoriteUpdateField[] = [];
  _favoritesError: string | null = null;
  _favoritesLoadedFor: string | null = null;
  _favoritesRetryAfter = 0;
  _favoritesLoading = false;
  _permitOptions: PermitOption[] = [];
  _permitOptionsLoaded = false;
  _permitOptionsLoading = false;
  _permitOptionsLoadPromise: Promise<void> | null = null;
  _formValues: Record<string, string> = {};
  _selectedFavoriteValue = "";
  _selectedEntryId: string | null = null;
  _startButtonSuccess = false;
  _startButtonSuccessTimeout: number | null = null;
  _startInFlight = false;
  _favoriteWriteInFlight = false;
  _paidState: "paid" | "free" | null = null;
  _windowKind: "current" | "next" | null = null;
  _windowStartIso: string | null = null;
  _windowEndIso: string | null = null;
  _balances: BalancePayload[] = [];
  _paidParkingStatusTsByEntryId = new Map<string, number>();
  _paidParkingStatusInFlightByEntryId = new Map<string, Promise<void>>();
  _paidParkingStatusByEntryId = new Map<string, PaidParkingStatus>();
  // Parking areas of the last successful status response; kept on fetch failure so a
  // chosen parking area is not silently replaced by the provider default.
  _parkingAreasByEntryId = new Map<string, ParkingAreaStatus[]>();
  // Whether a permit accepts a typed parking area ID outside its list.
  _parkingAreaFreeInputByEntryId = new Map<string, boolean>();
  _selectedParkingAreaIdByEntryId = new Map<string, string>();
  // Status of a typed free input parking area, fetched with its own paid hours.
  _typedParkingAreaByEntryId = new Map<string, ParkingAreaStatus>();
  // Translation key of why a typed parking area could not be loaded.
  _parkingAreaErrorByEntryId = new Map<string, string>();
  // Typed parking area ID whose times are loading, per entry; the start button
  // waits for it.
  _typedParkingAreaLookupByEntryId = new Map<string, string>();
  // Whether the user changed the start or end time since picking a typed parking
  // area; its loaded status then only fills empty times instead of replacing them.
  _timesEditedSinceParkingAreaPick = false;
  _pendingPermitDefaultsEntryId: string | null = null;
  _pendingPermitDefaultsForce = false;
  _statusRefreshHandle: number | null = null;
  _statusVisibilityHandler: (() => void) | null = null;
  _translationsReady = false;
  _translationsLanguage: string | null = null;
  _activeReservationsByPlate = new Map<
    string,
    Array<{ start: Date; end: Date }>
  >();
  _activeReservationsLoadedFor: string | null = null;
  _prevHaState?: string;
  _licensePlateFocused = false;
  _onClick = (event: Event) => this._handleClick(event);
  _onInput = (event: Event) => this._handleInput(event);
  _onChange = (event: Event) => this._handleChange(event);
  _onLicensePlateFocusIn = () => {
    if (this._licensePlateFocused) return;
    this._licensePlateFocused = true;
    this._requestRender();
  };
  _onLicensePlateFocusOut = () => {
    if (!this._licensePlateFocused) return;
    this._licensePlateFocused = false;
    this._requestRender();
  };
  _onPermitSelectChange = (event: Event) =>
    this._handlePermitSelectChange(event);
  _onParkingAreaSelectChange = (event: Event) =>
    this._handleParkingAreaSelectChange(event);
  _onFavoriteSelectChange = (event: Event) =>
    this._handleFavoriteSelectChange(event);
  _onReservationEnded = (event: Event) =>
    void this._handleReservationEnded(event);

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener(RESERVATION_ENDED_EVENT, this._onReservationEnded);
  }

  static async getConfigForm(hass?: HomeAssistant): Promise<{
    readonly schema: ReadonlyArray<Record<string, unknown>>;
  }> {
    return getCardConfigForm(hass);
  }

  static getConfigElement(): HTMLElement {
    return document.createElement("city-visitor-parking-card-editor");
  }

  static getStubConfig(): CardConfig {
    return {
      type: `custom:${CARD_TYPE}`,
      show_name: true,
      show_favorites: true,
      show_start_time: true,
      show_end_time: true,
    };
  }

  setConfig(config: CardConfig): void {
    if (!config || !config.type) {
      throw new Error(this._localize("message.invalid_config"));
    }
    const priorEntryId = this._getActiveEntryId();
    const priorAreaId = priorEntryId
      ? this._resolveParkingAreaId(priorEntryId)
      : null;
    const priorCardDefault = this._config?.default_parking_area_id;
    const priorShowName = this._config?.show_name ?? true;
    const priorShowFavorites = this._config?.show_favorites ?? true;
    this._config = {
      show_name: config.show_name !== false,
      show_favorites: config.show_favorites !== false,
      show_start_time: config.show_start_time !== false,
      show_end_time: config.show_end_time !== false,
      show_parking_area: config.show_parking_area !== false,
      ...config,
    };
    if (
      this._config.default_license_plate &&
      !this._formValues["licensePlate"]
    ) {
      this._setInputValue("licensePlate", this._config.default_license_plate);
    }
    if (priorShowName && !this._config.show_name) {
      this._resetFavoritesState();
      this._setInputValue("favorite", "");
    }
    if (priorShowFavorites && !this._config.show_favorites) {
      this._resetFavoritesState();
      this._setInputValue("favorite", "");
    }
    if (getConfigEntryId(this._config)) {
      this._selectedEntryId = null;
    }
    const entryId = this._getActiveEntryId();
    const entryChanged = entryId !== priorEntryId;
    if (entryId && priorCardDefault !== config.default_parking_area_id) {
      this._selectedParkingAreaIdByEntryId.delete(entryId);
      this._parkingAreaErrorByEntryId.delete(entryId);
    }
    if (this._config.device_id) {
      this._deviceId = this._config.device_id;
      this._deviceEntryId = getConfigEntryId(this._config) || priorEntryId;
      if (entryChanged) this._resetFavoritesState();
    } else if (entryChanged) {
      this._resetDeviceState();
    }
    this._syncEntryState(
      true,
      Boolean(entryId && priorAreaId !== this._resolveParkingAreaId(entryId)),
    );
  }

  set hass(hass: HomeAssistant) {
    const prev = this._prevHaState;
    this._prevHaState = hass.config?.state;
    this._hass = hass;
    const nextLanguage = getHassLanguage(hass) || navigator.language || "en";
    if (
      nextLanguage !== this._translationsLanguage ||
      !this._translationsReady
    ) {
      this._translationsReady = false;
      void ensureTranslations(this._hass).then(() => {
        this._translationsReady = true;
        this._translationsLanguage = nextLanguage;
        this.requestUpdate();
      });
    }
    if (prev !== "RUNNING" && hass.config?.state === "RUNNING") {
      invalidateFavoritesCache(this, { resetRetryAfter: true });
      this._paidParkingStatusTsByEntryId.clear();
    }
    this._syncEntryState(false);
  }

  disconnectedCallback(): void {
    window.removeEventListener(
      RESERVATION_ENDED_EVENT,
      this._onReservationEnded,
    );
    super.disconnectedCallback();
    this._clearStatusRefresh();
  }

  getCardSize(): number {
    return 4;
  }

  getGridOptions(): Record<string, number> {
    return {
      columns: 12,
      min_columns: 6,
      min_rows: 2,
    };
  }

  async _ensureDeviceId(): Promise<void> {
    if (!this._hass) return;
    const entryId = this._getActiveEntryId();
    if (!entryId) return;
    if (this._config?.device_id) {
      this._deviceId = this._config.device_id;
      this._deviceEntryId = getConfigEntryId(this._config) || entryId;
      return;
    }
    if (this._deviceEntryId === entryId && this._deviceId) return;
    const cachedDeviceId = this._deviceIdByEntryId.get(entryId);
    if (cachedDeviceId !== undefined) {
      this._deviceId = cachedDeviceId;
      this._deviceEntryId = entryId;
      this._requestRender();
      return;
    }
    if (this._deviceLoadPromise) return;
    this._deviceLoadPromise = this._hass
      .callWS<DeviceEntry[]>({ type: "config/device_registry/list" })
      .then((devices) => {
        const match = filterDomainDevicesForEntry(devices, entryId)[0];
        const deviceId = match ? match.id : null;
        this._deviceId = deviceId;
        if (deviceId) this._deviceIdByEntryId.set(entryId, deviceId);
        this._deviceEntryId = entryId;
      })
      .catch(() => {
        this._deviceId = null;
        this._deviceEntryId = entryId;
      })
      .finally(() => {
        this._deviceLoadPromise = null;
        this._requestRender();
      });
  }

  _ensurePermitOptions(): void {
    if (getConfigEntryId(this._config) || !this._hass) return;
    if (this._permitOptionsLoaded || this._permitOptionsLoadPromise) return;
    void this._loadPermitOptions();
  }

  _maybeSelectSinglePermit(): void {
    if (getConfigEntryId(this._config)) return;
    if (!this._permitOptionsLoaded || this._permitOptions.length !== 1) return;
    if (this._getActiveEntryId()) return;
    this._handlePermitChange(this._permitOptions[0].id);
  }

  async _loadPermitOptions(): Promise<void> {
    if (!this._hass || getConfigEntryId(this._config)) return;
    const hass = this._hass;
    if (this._permitOptionsLoadPromise) return this._permitOptionsLoadPromise;
    this._permitOptionsLoading = true;
    this._requestRender();
    const loadPromise = (async () => {
      try {
        const result = await fetchPermitEntries(hass);
        this._permitOptions = buildPermitOptions(result);
        this._permitOptionsLoaded = true;
        this._maybeSelectSinglePermit();
      } catch {
        this._permitOptions = [];
        this._permitOptionsLoaded = false;
      } finally {
        this._permitOptionsLoading = false;
        this._permitOptionsLoadPromise = null;
        this._requestRender();
      }
    })();
    this._permitOptionsLoadPromise = loadPromise;
    return loadPromise;
  }

  async _maybeLoadFavorites(): Promise<void> {
    if (
      !this._hass ||
      !this._config?.show_favorites ||
      !this._config?.show_name
    )
      return;
    if (!isHassRunning(this._hass)) return;
    const entryId = this._getActiveEntryId();
    if (!entryId) return;
    if (this._permitOptions.some((o) => o.id === entryId && o.disabled)) return;
    if (Date.now() < this._favoritesRetryAfter) return;
    if (this._favoritesLoading) return;
    if (this._favoritesLoadedFor === entryId) return;
    this._favoritesLoadedFor = entryId;
    this._favoritesError = null;
    this._favoritesLoading = true;
    this._requestRender();
    try {
      const result = await this._hass.callWS<FavoritesResponse>({
        type: WS_LIST_FAVORITES,
        config_entry_id: entryId,
      });
      if (this._getActiveEntryId() !== entryId) return;
      this._favorites = result.favorites;
      this._favoriteOptions = buildFavoriteOptions(result.favorites);
      this._favoriteUpdateFields = result.favorite_update_fields;
      if (!this._selectedFavorite()) this._selectedFavoriteValue = "";
      this._favoritesRetryAfter = 0;
    } catch (err: unknown) {
      if (this._getActiveEntryId() !== entryId) return;
      invalidateFavoritesCache(this);
      this._favoritesRetryAfter = Date.now() + 15000;
      this._favorites = [];
      this._favoriteOptions = [];
      this._favoriteUpdateFields = [];
      this._favoritesError = this._errorMessage(
        err,
        "message.load_favorites_failed",
      );
    } finally {
      if (this._getActiveEntryId() === entryId) {
        this._favoritesLoading = false;
        this._requestRender();
      }
    }
  }

  async _loadPaidParkingStatusForEntry(entryId: string): Promise<void> {
    if (!this._hass || !entryId) return;
    const hass = this._hass;
    const force = this._pendingPermitDefaultsEntryId === entryId;
    const now = Date.now();
    const lastTs = this._paidParkingStatusTsByEntryId.get(entryId);
    if (!force && lastTs !== undefined && now - lastTs < STATUS_THROTTLE_MS)
      return;
    const inFlight = this._paidParkingStatusInFlightByEntryId.get(entryId);
    if (inFlight) return inFlight;
    const loadPromise = (async () => {
      let areaChanged = false;
      let status: PaidParkingStatus;
      try {
        const payload = await hass.callWS<PaidParkingStatusResponse>({
          type: WS_GET_STATUS,
          config_entry_id: entryId,
        });
        const priorAreaId = this._resolveParkingAreaId(entryId);
        status = normalizePaidParkingStatus(payload);
        this._parkingAreasByEntryId.set(
          entryId,
          normalizeParkingAreas(payload),
        );
        this._parkingAreaFreeInputByEntryId.set(
          entryId,
          parkingAreaFreeInput(payload),
        );
        areaChanged =
          (priorAreaId !== null ||
            this._configuredParkingAreaId(entryId) !== null) &&
          priorAreaId !== this._resolveParkingAreaId(entryId);
      } catch {
        status = EMPTY_PAID_PARKING_STATUS;
      }
      this._paidParkingStatusByEntryId.set(entryId, status);
      if (entryId === this._getActiveEntryId()) {
        applyPaidParkingStatus(
          this,
          this._getEffectivePaidParkingStatus(entryId),
        );
        this._applyPendingPermitDefaults(entryId, areaChanged);
        // Keep the window of a typed parking area current too.
        const picked = this._pickedParkingAreaId(entryId);
        const typed = this._typedParkingAreaByEntryId.get(entryId);
        // A failed lookup has no cached status; retry it only when it failed
        // transiently (a rejected ID would be rejected again).
        const retryFailed =
          this._parkingAreaErrorByEntryId.get(entryId) ===
          PARKING_AREA_FAILED_KEY;
        if (picked && (typed?.parking_area_id === picked || retryFailed)) {
          void this._loadTypedParkingArea(entryId, picked, retryFailed);
        }
      }
      this._paidParkingStatusTsByEntryId.set(entryId, Date.now());
      this._paidParkingStatusInFlightByEntryId.delete(entryId);
      this._requestRender();
    })();
    this._paidParkingStatusInFlightByEntryId.set(entryId, loadPromise);
    return loadPromise;
  }

  _selectedFavorite(): FavoriteItem | undefined {
    return this._selectedFavoriteValue
      ? this._favorites.find(
          (favorite) =>
            favoriteOptionValue(favorite) === this._selectedFavoriteValue,
        )
      : undefined;
  }

  _getFavoriteAction(): FavoriteAction | null {
    if (
      !this._config?.show_favorites ||
      !this._config.show_name ||
      !this._deviceId ||
      this._favoritesLoadedFor !== this._getActiveEntryId() ||
      this._isInEditor() ||
      this._favoritesLoading ||
      this._favoritesError
    )
      return null;
    return getFavoriteAction(
      this._favorites,
      this._selectedFavorite(),
      this._favoriteUpdateFields,
      this._getInputValue("licensePlate").trim(),
      this._getInputValue("favorite").trim(),
    );
  }

  render(): TemplateResult {
    if (!this._config) return html``;
    if (!this._hass || this._hass.config?.state === "NOT_RUNNING") {
      return renderLoadingCard(this._hass ?? getGlobalHass<HomeAssistant>());
    }
    if (!this._translationsReady) return html``;

    const priorLicense = this._getInputValue("licensePlate");
    const priorStartDateTime = this._getInputValue("startDateTime");
    const priorEndDateTime = this._getInputValue("endDateTime");
    const priorFavorite = this._getInputValue("favorite");

    const title = this._config.title || "";
    const icon = this._config.icon;
    const showName = this._config.show_name ?? true;
    const showFavorites = this._config.show_favorites ?? true;
    const showStart = this._config.show_start_time ?? true;
    const showEnd = this._config.show_end_time ?? true;
    const activeEntryId = this._getActiveEntryId();
    const showPermitPicker =
      !getConfigEntryId(this._config) &&
      !(this._permitOptionsLoaded && this._permitOptions.length === 1);
    const hasTarget = Boolean(activeEntryId);
    const hasLicense = Boolean(priorLicense.trim());
    const favoriteValue = hasTarget ? priorFavorite : "";
    const hasDevice = Boolean(this._deviceId);
    const controlsDisabled = this._isInEditor();
    const localizeFn = this._localize;
    const permitSelectValue = activeEntryId ?? "";
    const permitSelectDisabled =
      controlsDisabled ||
      this._permitOptionsLoading ||
      this._favoriteWriteInFlight;
    const selectedPermitDisabled = Boolean(
      activeEntryId &&
      this._permitOptions.find((o) => o.id === activeEntryId)?.disabled,
    );
    // Parking areas arrive with the integration's default parking area first.
    const parkingAreas = activeEntryId
      ? (this._parkingAreasByEntryId.get(activeEntryId) ?? [])
      : [];
    const selectedParkingAreaId = activeEntryId
      ? this._resolveParkingAreaId(activeEntryId)
      : null;
    const parkingAreaFreeInput = activeEntryId
      ? this._parkingAreaFreeInputByEntryId.get(activeEntryId) === true
      : false;
    // Without a permit only the preview shows an (empty) parking area field: there the
    // permit picker is read-only, so any permit with parking areas stands in for it.
    const showParkingAreaField =
      this._config.show_parking_area !== false &&
      (offersParkingAreaChoice(parkingAreas, parkingAreaFreeInput) ||
        (controlsDisabled &&
          !activeEntryId &&
          this._permitOptions.some((option) =>
            offersParkingAreaChoice(
              this._parkingAreasByEntryId.get(option.id) ?? [],
              this._parkingAreaFreeInputByEntryId.get(option.id) === true,
            ),
          )));
    const favoriteAction = this._getFavoriteAction();
    const favoriteSelectDisabled =
      controlsDisabled ||
      this._favoritesLoading ||
      this._favoriteWriteInFlight ||
      selectedPermitDisabled;
    const { start: resolvedStart, end: resolvedEnd } = this._resolveTimes();
    const plateAlreadyActive = (() => {
      if (!hasLicense || !resolvedStart || !resolvedEnd) return false;
      const plateKey = normalizePlateValue(priorLicense);
      const existing = this._activeReservationsByPlate.get(plateKey);
      if (!existing) return false;
      return existing.some(
        (r) => r.start < resolvedEnd && r.end > resolvedStart,
      );
    })();
    const startDisabled =
      controlsDisabled ||
      !hasDevice ||
      !hasTarget ||
      !hasLicense ||
      plateAlreadyActive ||
      this._favoriteWriteInFlight ||
      this._startInFlight ||
      this._parkingAreaPending(activeEntryId);
    const todayStart = new Date();
    todayStart.setHours(0, 0, 0, 0);
    const minDateTime = formatDateTimeLocal(todayStart);
    return html`
      <ha-card
        @click=${this._onClick}
        @input=${this._onInput}
        @change=${this._onChange}
      >
        ${renderCardHeader(title, icon)}
        <div class="card-content">
          ${showPermitPicker
            ? renderPermitSelect({
                hass: this._hass,
                label: localizeFn("field.permit"),
                value: permitSelectValue,
                disabled: permitSelectDisabled,
                preview: controlsDisabled,
                onSelected: this._onPermitSelectChange,
              })
            : nothing}
          ${showParkingAreaField
            ? renderParkingAreaSelect({
                hass: this._hass,
                label: localizeFn("field.parking_area"),
                parkingAreas,
                value: selectedParkingAreaId ?? "",
                disabled: controlsDisabled || selectedPermitDisabled,
                preview: controlsDisabled,
                customValue: parkingAreaFreeInput,
                error: activeEntryId
                  ? this._parkingAreaError(activeEntryId)
                  : null,
                onSelected: this._onParkingAreaSelectChange,
              })
            : nothing}
          ${showName
            ? html`
                ${showFavorites && !controlsDisabled
                  ? renderFavoriteSelect({
                      value: this._selectedFavoriteValue,
                      disabled: favoriteSelectDisabled,
                      hass: this._hass,
                      options: this._favoriteOptions,
                      error: this._favoritesError,
                      localize: localizeFn,
                      onSelected: this._onFavoriteSelectChange,
                      wrapSelect: (content) =>
                        keyed(activeEntryId ?? "", content),
                    })
                  : nothing}
                <div class="row">
                  <ha-input
                    id="favorite"
                    appearance="material"
                    .label=${localizeFn("field.name")}
                    .value=${favoriteValue}
                    ?disabled=${controlsDisabled ||
                    selectedPermitDisabled ||
                    this._favoriteWriteInFlight}
                  ></ha-input>
                </div>
              `
            : nothing}
          <div class="row">
            <ha-input
              id="licensePlate"
              appearance="material"
              with-clear
              .label=${localizeFn("field.license_plate")}
              placeholder=${this._licensePlateFocused
                ? localizeFn("placeholder.license_plate")
                : ""}
              .value=${priorLicense}
              ?disabled=${controlsDisabled ||
              selectedPermitDisabled ||
              this._favoriteWriteInFlight}
              @focusin=${this._onLicensePlateFocusIn}
              @focusout=${this._onLicensePlateFocusOut}
            ></ha-input>
          </div>
          ${showStart || showEnd
            ? html`
                <div class="row datetime-fields">
                  ${showStart
                    ? html`
                        <div class="datetime-row">
                          <ha-input
                            appearance="material"
                            type="datetime-local"
                            id="startDateTime"
                            .label=${localizeFn("field.start_time")}
                            .value=${priorStartDateTime}
                            .min=${minDateTime}
                            ?disabled=${controlsDisabled ||
                            selectedPermitDisabled}
                            @input=${this._onInput}
                            @change=${this._onChange}
                          ></ha-input>
                        </div>
                      `
                    : nothing}
                  ${showEnd
                    ? html`
                        <div class="datetime-row">
                          <ha-input
                            appearance="material"
                            type="datetime-local"
                            id="endDateTime"
                            .label=${localizeFn("field.end_time")}
                            .value=${priorEndDateTime}
                            .min=${minDateTime}
                            ?disabled=${controlsDisabled ||
                            selectedPermitDisabled}
                            @input=${this._onInput}
                            @change=${this._onChange}
                          ></ha-input>
                        </div>
                      `
                    : nothing}
                </div>
              `
            : nothing}
          ${renderFavoriteActionRow({
            favoriteAction: favoriteAction?.kind,
            favoriteActionDisabled:
              this._favoriteWriteInFlight || this._startInFlight,
            startInFlight: this._startInFlight,
            startButtonSuccess: this._startButtonSuccess,
            startButtonWarning: selectedPermitDisabled,
            startButtonTimeConflict: plateAlreadyActive,
            startDisabled,
            hasTarget,
            balances: selectCardBalances(this._balances, this._config.balances),
            language: getHassLanguage(this._hass),
            localize: localizeFn,
          })}
        </div>
      </ha-card>
    `;
  }

  updated(): void {
    if (!this._config) return;
    const controlsDisabled = this._isInEditor();
    this.toggleAttribute("data-preview", controlsDisabled);
    if (controlsDisabled) this._loadPreviewPermitParkingAreas();
  }

  /**
   * The preview's permit picker is read-only, so without a configured permit
   * no permit gets selected and no parking areas load. Load the parking areas of every permit
   * so the preview can still show the parking area field the dashboard card offers.
   */
  _loadPreviewPermitParkingAreas(): void {
    if (this._getActiveEntryId() || !this._permitOptionsLoaded) return;
    for (const option of this._permitOptions) {
      if (
        option.disabled ||
        this._paidParkingStatusTsByEntryId.has(option.id)
      ) {
        continue;
      }
      void this._loadPaidParkingStatusForEntry(option.id);
    }
  }

  _handleClick(event: Event): void {
    if (this._isInEditor()) return;
    const path = event.composedPath() as HTMLElement[];
    const findById = (id: string): HTMLElement | undefined =>
      path.find((el) => el instanceof HTMLElement && el.id === id);
    const favoriteButton = findById("favoriteAction");
    if (favoriteButton) {
      void this._writeFavorite(favoriteButton.dataset.action);
      return;
    }
    const startButton = findById("startReservation");
    if (startButton) void this._handleStart();
  }

  _handleInput(event: Event): void {
    const field = this._getValueFromEvent(event, INPUT_VALUE_IDS);
    if (field) this._setInputValue(field.id, field.value);
    if (field?.id === "startDateTime" || field?.id === "endDateTime") {
      this._timesEditedSinceParkingAreaPick = true;
    }
    if (field?.id === "startDateTime") {
      this._syncEndDateWithStart();
    }
  }

  _handleChange(event: Event): void {
    const target = event.target as HTMLElement | null;
    if (!target) return;
    const field = this._getValueFromEvent(event, CHANGE_VALUE_IDS);
    if (field) this._setInputValue(field.id, field.value);
    if (field?.id === "startDateTime" || field?.id === "endDateTime") {
      this._timesEditedSinceParkingAreaPick = true;
    }
    if (field?.id === "startDateTime") {
      this._syncEndDateWithStart();
    }
  }

  _handlePermitSelectChange(event: Event): void {
    if (this._isInEditor()) return;
    const target = event.currentTarget as
      | (HTMLElement & { value?: string })
      | null;
    this._handlePermitChange(extractEventValue(event, target));
  }

  _handleParkingAreaSelectChange(event: Event): void {
    if (this._isInEditor()) return;
    const entryId = this._getActiveEntryId();
    const target = event.currentTarget as
      | (HTMLElement & { value?: string })
      | null;
    const parkingAreaId = extractEventValue(event, target).trim();
    if (!entryId || !parkingAreaId) return;
    const parkingAreas = this._parkingAreasByEntryId.get(entryId) ?? [];
    if (
      this._parkingAreaFreeInputByEntryId.get(entryId) !== true &&
      !parkingAreas.some(
        (parkingArea) => parkingArea.parking_area_id === parkingAreaId,
      )
    )
      return;
    // Selecting the ID again retries a failed lookup.
    if (
      this._resolveParkingAreaId(entryId) === parkingAreaId &&
      !this._parkingAreaErrorByEntryId.has(entryId)
    )
      return;
    const previousParkingArea = this._resolveParkingArea(entryId);
    this._selectedParkingAreaIdByEntryId.set(entryId, parkingAreaId);
    this._parkingAreaErrorByEntryId.delete(entryId);
    this._timesEditedSinceParkingAreaPick = false;
    if (this._resolveParkingArea(entryId) !== previousParkingArea) {
      applyPaidParkingStatus(
        this,
        this._getEffectivePaidParkingStatus(entryId),
      );
      this._applyStatusDefaultsToForm(true);
    }
    if (
      !parkingAreas.some(
        (parkingArea) => parkingArea.parking_area_id === parkingAreaId,
      )
    ) {
      // A typed ID: fetch its own paid hours, then show them like a listed area.
      void this._loadTypedParkingArea(entryId, parkingAreaId, true);
    }
    this._requestRender();
  }

  /**
   * Loads the status of a typed parking area. A response for an ID the user no
   * longer picked is dropped; an ID the provider rejects shows a warning below the
   * parking area field.
   */
  async _loadTypedParkingArea(
    entryId: string,
    parkingAreaId: string,
    applyDefaults: boolean,
  ): Promise<void> {
    if (!this._hass) return;
    // Only a lookup that sets the form's times holds back the start button.
    if (applyDefaults) {
      this._typedParkingAreaLookupByEntryId.set(entryId, parkingAreaId);
      this._requestRender();
    }
    let parkingArea: ParkingAreaStatus;
    try {
      parkingArea = await fetchParkingAreaStatus(
        this._hass,
        entryId,
        parkingAreaId,
      );
    } catch (err: unknown) {
      this._endTypedParkingAreaLookup(entryId, parkingAreaId);
      if (this._pickedParkingAreaId(entryId) !== parkingAreaId) return;
      this._typedParkingAreaByEntryId.delete(entryId);
      this._parkingAreaErrorByEntryId.set(
        entryId,
        isInvalidParkingAreaError(err)
          ? "message.invalid_parking_area"
          : PARKING_AREA_FAILED_KEY,
      );
      this._requestRender();
      return;
    }
    this._endTypedParkingAreaLookup(entryId, parkingAreaId);
    if (this._pickedParkingAreaId(entryId) !== parkingAreaId) return;
    this._typedParkingAreaByEntryId.set(entryId, parkingArea);
    this._parkingAreaErrorByEntryId.delete(entryId);
    if (entryId === this._getActiveEntryId()) {
      applyPaidParkingStatus(
        this,
        this._getEffectivePaidParkingStatus(entryId),
      );
      // Times the user changed while the lookup was pending (or since a failed
      // lookup) are kept; only empty or past times are filled in.
      if (applyDefaults)
        this._applyStatusDefaultsToForm(!this._timesEditedSinceParkingAreaPick);
    }
    this._requestRender();
  }

  /** Ends a pending lookup unless a newer one for another ID replaced it. */
  _endTypedParkingAreaLookup(entryId: string, parkingAreaId: string): void {
    if (this._typedParkingAreaLookupByEntryId.get(entryId) === parkingAreaId) {
      this._typedParkingAreaLookupByEntryId.delete(entryId);
    }
  }

  /** Wait for a typed pick or the first area list needed to resolve a card default. */
  _parkingAreaPending(entryId: string | null): boolean {
    if (!entryId) return false;
    const pending = this._typedParkingAreaLookupByEntryId.get(entryId);
    return (
      (pending !== undefined &&
        pending === this._pickedParkingAreaId(entryId)) ||
      (this._configuredParkingAreaId(entryId) !== null &&
        !this._parkingAreasByEntryId.has(entryId))
    );
  }

  /** Localized warning for a typed parking area that could not be loaded, if any. */
  _parkingAreaError(entryId: string): string | null {
    const key = this._parkingAreaErrorByEntryId.get(entryId);
    return key ? this._localize(key) : null;
  }

  /**
   * Parking area the card uses for an entry's status: the user's pick (listed, or a
   * typed ID once its status is loaded) or the default.
   */
  _resolveParkingArea(entryId: string): ParkingAreaStatus | null {
    const parkingAreas = this._parkingAreasByEntryId.get(entryId) ?? [];
    const picked = this._pickedParkingAreaId(entryId);
    const typed = this._typedParkingAreaByEntryId.get(entryId);
    const listed = resolveCardParkingArea(
      parkingAreas,
      picked,
      this._configuredParkingAreaId(entryId),
    );
    return typed &&
      typed.parking_area_id === picked &&
      listed?.parking_area_id !== picked
      ? typed
      : listed;
  }

  /** Parking area ID the card books in for an entry, including a typed free input ID. */
  _resolveParkingAreaId(entryId: string): string | null {
    return resolveCardParkingAreaId(
      this._parkingAreasByEntryId.get(entryId) ?? [],
      this._pickedParkingAreaId(entryId),
      this._parkingAreaFreeInputByEntryId.get(entryId) === true,
      this._configuredParkingAreaId(entryId),
    );
  }

  _configuredParkingAreaId(entryId: string): string | null {
    // A card default belongs to its configured permit, not any other permit.
    return getConfigEntryId(this._config) === entryId
      ? this._config?.default_parking_area_id || null
      : null;
  }

  _pickedParkingAreaId(entryId: string): string | null {
    // The card default still applies with the picker hidden; a session pick does not.
    return this._config?.show_parking_area !== false
      ? (this._selectedParkingAreaIdByEntryId.get(entryId) ?? null)
      : null;
  }

  /** Parking area status of an entry with the selected parking area's state and window applied. */
  _getEffectivePaidParkingStatus(entryId: string): PaidParkingStatus | null {
    const status = this._paidParkingStatusByEntryId.get(entryId);
    if (!status) return null;
    return applyParkingAreaToStatus(status, this._resolveParkingArea(entryId));
  }

  _handleFavoriteSelectChange(event: Event): void {
    if (
      !this._config?.show_favorites ||
      !this._config?.show_name ||
      this._isInEditor() ||
      this._favoriteWriteInFlight
    )
      return;
    const select = event.currentTarget as
      | (HTMLElement & { value?: string })
      | null;
    const value = extractEventValue(event, select);
    if (value === this._selectedFavoriteValue) return;
    this._selectedFavoriteValue = value;
    const favorite = this._selectedFavorite();
    this._setInputValue("favorite", favorite?.name ?? "");
    this._setInputValue("licensePlate", favorite?.license_plate ?? "");
    this._requestRender();
  }

  _handlePermitChange(value: string): void {
    if (!value) {
      this._selectedEntryId = null;
      setPendingPermitDefaults(this, null);
      this._clearStatusRefresh();
      this._resetDeviceState();
      this._clearPermitScopedFormValues();
      this._setInputValue("licensePlate", "");
      this._clearStatus();
      return;
    }
    if (
      value === this._selectedEntryId &&
      this._deviceEntryId === value &&
      this._deviceId
    ) {
      return;
    }
    this._selectedEntryId = value;
    setPendingPermitDefaults(this, value, true);
    this._resetDeviceState();
    this._setInputValue("favorite", "");
    applyPaidParkingStatus(this, this._getEffectivePaidParkingStatus(value));
    this._applyStatusDefaultsToForm(true);
    this._clearStatus();
    this._ensureDeviceId();
    this._maybeLoadFavorites();
    void this._loadPaidParkingStatusForEntry(value);
    void this._loadActivePlates(value);
    this._setupStatusRefresh(value);
  }

  _resetFavoritesState(): void {
    invalidateFavoritesCache(this, {
      resetRetryAfter: true,
      clearLoading: true,
    });
    this._selectedFavoriteValue = "";
    this._favorites = [];
    this._favoriteOptions = [];
    this._favoriteUpdateFields = [];
  }

  _resetDeviceState(): void {
    this._deviceId = null;
    this._deviceEntryId = null;
    applyPaidParkingStatus(this, null);
    this._resetFavoritesState();
    this._activeReservationsByPlate = new Map();
    this._activeReservationsLoadedFor = null;
  }

  _clearPermitScopedFormValues(): void {
    const hadValues =
      Boolean(this._formValues.licensePlate) ||
      Boolean(this._formValues.favorite);
    delete this._formValues.licensePlate;
    delete this._formValues.favorite;
    if (hadValues) this._requestRender();
  }

  _syncEntryState(forceSetupRefresh: boolean, forceDefaults = false): void {
    const entryId = this._getActiveEntryId();
    applyPaidParkingStatus(
      this,
      entryId ? this._getEffectivePaidParkingStatus(entryId) : null,
    );
    this._applyStatusDefaultsToForm(forceDefaults);
    if (getConfigEntryId(this._config) && entryId) {
      setPendingPermitDefaults(
        this,
        entryId,
        forceDefaults ||
          (this._pendingPermitDefaultsEntryId === entryId &&
            this._pendingPermitDefaultsForce),
      );
    }
    this._requestRender();
    this._ensureDeviceId();
    this._ensurePermitOptions();
    this._maybeSelectSinglePermit();
    if (entryId) void this._loadPaidParkingStatusForEntry(entryId);
    if (forceSetupRefresh || this._statusRefreshHandle === null) {
      this._setupStatusRefresh(entryId);
    }
    void this._maybeLoadFavorites();
    if (entryId) void this._loadActivePlates(entryId);
  }

  _setupStatusRefresh(entryId: string | null): void {
    this._clearStatusRefresh();
    if (!getConfigEntryId(this._config) || !entryId) return;
    const refresh = (): void => {
      if (!this._hass) return;
      const activeEntryId = this._getActiveEntryId();
      if (!activeEntryId || activeEntryId !== entryId) return;
      setPendingPermitDefaults(this, entryId);
      void this._loadPaidParkingStatusForEntry(entryId);
      // Invalidate active-plate cache so the next render re-fetches and
      // picks up reservations ended or changed outside this card.
      this._activeReservationsLoadedFor = null;
      void this._loadActivePlates(entryId);
    };
    this._statusRefreshHandle = window.setInterval(refresh, STATUS_REFRESH_MS);
    this._statusVisibilityHandler = () => {
      if (document.visibilityState === "visible") refresh();
    };
    document.addEventListener(
      "visibilitychange",
      this._statusVisibilityHandler,
    );
  }

  _clearStatusRefresh(): void {
    if (this._statusRefreshHandle !== null) {
      window.clearInterval(this._statusRefreshHandle);
      this._statusRefreshHandle = null;
    }
    if (this._statusVisibilityHandler !== null) {
      document.removeEventListener(
        "visibilitychange",
        this._statusVisibilityHandler,
      );
      this._statusVisibilityHandler = null;
    }
  }

  _applyPendingPermitDefaults(entryId: string, areaChanged: boolean): void {
    if (!areaChanged && this._pendingPermitDefaultsEntryId !== entryId) return;
    this._applyStatusDefaultsToForm(
      areaChanged || this._pendingPermitDefaultsForce,
    );
    setPendingPermitDefaults(this, null, false);
  }

  async _writeFavorite(expected: string | undefined): Promise<void> {
    if (
      !this._hass ||
      !this._deviceId ||
      this._favoriteWriteInFlight ||
      this._startInFlight
    )
      return;
    const action = this._getFavoriteAction();
    if (!action || action.kind !== expected) return;

    const [working, succeeded, failed] = FAVORITE_FEEDBACK[action.kind];
    const entryId = this._getActiveEntryId();
    const licensePlate = normalizePlateValue(
      this._getInputValue("licensePlate"),
    );
    const name = this._getInputValue("favorite").trim();
    this._favoriteWriteInFlight = true;
    this._setStatus(this._localize(`message.${working}`), "info", 5000);
    this._requestRender();
    let failure: string | null = null;
    try {
      await this._hass.callService(DOMAIN, `${action.kind}_favorite`, {
        device_id: this._deviceId,
        ...action.data,
      });
    } catch (err: unknown) {
      failure = this._errorMessage(err, `message.${failed}`);
    }

    // A replacement may have been created even when removing the original failed.
    if (this._getActiveEntryId() === entryId) {
      invalidateFavoritesCache(this, { resetRetryAfter: true });
      await this._maybeLoadFavorites();
      if (this._getActiveEntryId() === entryId) {
        if (!failure && action.kind === "remove") {
          if (this._favoritesError || this._selectedFavorite()) {
            failure = this._localize(`message.${failed}`);
          } else {
            this._setInputValue("licensePlate", "");
            this._setInputValue("favorite", "");
          }
        } else if (action.kind !== "remove") {
          // A replacement can have a new ID. Only reselect an unambiguous match.
          const matches = this._favorites.filter(
            (item) =>
              normalizePlateValue(item.license_plate) === licensePlate &&
              (item.name?.trim() ?? "") === name,
          );
          if (matches.length === 1) {
            this._selectedFavoriteValue = failure
              ? ""
              : favoriteOptionValue(matches[0]);
          }
        }
        if (failure) {
          this._setStatus(failure, "warning");
        } else {
          this._setStatus(
            this._localize(`message.${succeeded}`),
            "success",
            5000,
          );
        }
      }
    }
    this._favoriteWriteInFlight = false;
    this._requestRender();
  }

  async _handleStart(): Promise<void> {
    if (!this._hass) return;
    if (!this._deviceId) {
      this._setStatus(
        this._localize("message.select_permit_before_start"),
        "warning",
      );
      this._requestRender();
      return;
    }
    if (this._startInFlight) return;
    // Wait until the selected or configured area's times have been resolved.
    if (this._parkingAreaPending(this._getActiveEntryId())) return;
    this._startInFlight = true;
    this._requestRender();
    const license = this._getInputValue("licensePlate").trim();
    const { start, end } = this._resolveTimes();
    const validationError = !license
      ? "message.license_plate_required"
      : !start || !end
        ? "message.start_end_required"
        : end <= start
          ? "message.end_before_start"
          : null;
    if (validationError) {
      this._setStatus(this._localize(validationError), "warning");
      this._startInFlight = false;
      this._requestRender();
      await triggerProgressButtonFeedback(this, "#startReservation", "error");
      return;
    }
    const name = this._getInputValue("favorite").trim();
    let confirmed: StartReservationResponse | undefined;
    try {
      const activeEntryId = this._getActiveEntryId();
      const parkingAreaId = activeEntryId
        ? this._resolveParkingAreaId(activeEntryId)
        : null;
      // The service returns the reservation as the provider confirmed it.
      const result = await this._hass.callService<
        ServiceCallResult<StartReservationResponse>
      >(
        DOMAIN,
        "start_reservation",
        {
          device_id: this._deviceId,
          start_time: start!.toISOString(),
          end_time: end!.toISOString(),
          license_plate: license,
          // Permits without parking areas send no parking_area_id at all.
          ...(parkingAreaId ? { parking_area_id: parkingAreaId } : {}),
        },
        undefined,
        true,
        true,
      );
      confirmed = result?.response;
    } catch (err: unknown) {
      const message = this._errorMessage(
        err,
        "message.reservation_start_failed",
      );
      this._setStatus(message, "warning");
      this._startInFlight = false;
      this._requestRender();
      await triggerProgressButtonFeedback(this, "#startReservation", "error");
      return;
    }
    const now = new Date();
    this._setStatus(
      startedReservationMessage(
        // Without a response (never sent by this integration) the requested
        // times stand in.
        confirmed ?? {
          start_time: start!.toISOString(),
          end_time: end!.toISOString(),
          status: start! <= now ? "active" : "planned",
        },
        now,
        getHassLanguage(this._hass) || navigator.language || "en",
        this._localize,
      ),
      "success",
      5000,
    );
    this._setStartButtonSuccess();
    this._startInFlight = false;
    this._selectedFavoriteValue = "";
    this._setInputValue("licensePlate", "");
    this._setInputValue("favorite", "");
    this._activeReservationsLoadedFor = null;
    const activeEntryId = this._getActiveEntryId();
    // The start service refreshed the coordinator before it returned.
    if (activeEntryId) void this._loadActivePlates(activeEntryId, false);
    this._requestRender();
    await triggerProgressButtonFeedback(this, "#startReservation", "success");
    window.dispatchEvent(
      new CustomEvent(RESERVATION_STARTED_EVENT, {
        detail: {
          device_id: this._deviceId,
          license_plate: license,
          name,
        },
      }),
    );
  }

  _setStartButtonSuccess(): void {
    if (this._startButtonSuccessTimeout) {
      window.clearTimeout(this._startButtonSuccessTimeout);
    }
    this._startButtonSuccess = true;
    this._requestRender();
    this._startButtonSuccessTimeout = window.setTimeout(() => {
      this._startButtonSuccess = false;
      this._startButtonSuccessTimeout = null;
      this._requestRender();
    }, 1000);
  }

  _resolveTimes(): { start: Date | null; end: Date | null } {
    const now = new Date();
    if (!this._config) return { start: null, end: null };
    // Without a start field the reservation starts now; the library moves a
    // start that has passed to the earliest start the provider accepts.
    const fallbackStart = now;
    const startValue = this._config.show_start_time
      ? this._getInputValue("startDateTime")
      : "";
    const start = parseDateTimeValue(startValue) ?? fallbackStart;
    const endValue = this._config.show_end_time
      ? this._getInputValue("endDateTime")
      : "";
    const end =
      parseDateTimeValue(endValue) ??
      new Date(start.getTime() + 60 * 60 * 1000);
    return { start, end };
  }

  _getInputValue(id: string): string {
    return this._formValues[id] ?? "";
  }

  _getValueFromEvent(
    event: Event,
    ids: Set<string>,
  ): { id: string; value: string } | null {
    const customEvent = event as CustomEvent<{ value?: string | null }>;
    const detailValue = customEvent.detail?.value;
    const path = event.composedPath();
    let element: (HTMLElement & { value?: string }) | null = null;
    let inputElement: HTMLInputElement | HTMLTextAreaElement | null = null;
    for (const node of path) {
      if (!element && node instanceof HTMLElement && ids.has(node.id)) {
        element = node as HTMLElement & { value?: string };
        if (typeof detailValue === "string") break;
        continue;
      }
      if (
        !inputElement &&
        (node instanceof HTMLInputElement ||
          node instanceof HTMLTextAreaElement)
      ) {
        inputElement = node;
      }
      if (element && inputElement) break;
    }
    if (!element) return null;
    if (typeof detailValue === "string") {
      return { id: element.id, value: detailValue };
    }
    const value = inputElement?.value ?? element.value ?? "";
    return { id: element.id, value };
  }

  _setInputValue(id: string, value: string): void {
    if (this._formValues[id] === value) return;
    this._formValues[id] = value;
    this._requestRender();
  }

  _getStatusDefaultTimes(now: Date): { start: Date; end: Date } {
    const window = this._getRelevantWindowTimes();
    if (window) {
      return {
        start: this._resolveDefaultStart(window.start, now),
        end: this._normalizeEndOfDayDisplay(window.end),
      };
    }
    const start = new Date(now);
    const end = new Date(now);
    end.setHours(23, 59, 0, 0);
    return { start, end };
  }

  _getRelevantWindowTimes(): { start: Date; end: Date } | null {
    const validKind =
      (this._paidState === "paid" && this._windowKind === "current") ||
      (this._paidState === "free" && this._windowKind === "next");
    if (!validKind) return null;
    const start = parseDateTimeValue(this._windowStartIso);
    const end = parseDateTimeValue(this._windowEndIso);
    if (!start || !end || end <= start) return null;
    return { start, end };
  }

  _normalizeEndOfDayDisplay(end: Date): Date {
    if (end.getHours() !== 0 || end.getMinutes() !== 0) return end;
    const normalized = new Date(end);
    normalized.setMinutes(normalized.getMinutes() - 1);
    return normalized;
  }

  _resolveDefaultStart(start: Date, now: Date): Date {
    return start > now ? start : new Date(now);
  }

  _syncEndDateWithStart(): void {
    if (!this._config?.show_start_time || !this._config?.show_end_time) return;
    const start = parseDateTimeValue(this._getInputValue("startDateTime"));
    const end = parseDateTimeValue(this._getInputValue("endDateTime"));
    if (!start || !end) return;
    if (
      start.getFullYear() === end.getFullYear() &&
      start.getMonth() === end.getMonth() &&
      start.getDate() === end.getDate()
    ) {
      return;
    }
    const syncedEnd = new Date(end);
    syncedEnd.setFullYear(
      start.getFullYear(),
      start.getMonth(),
      start.getDate(),
    );
    this._setInputValue("endDateTime", formatDateTimeLocal(syncedEnd));
  }

  _applyStatusDefaultsToForm(force = false): void {
    if (!this._config) return;
    const now = new Date();
    const defaults = this._getStatusDefaultTimes(now);
    if (this._config.show_start_time) {
      const current = force
        ? null
        : parseDateTimeValue(this._getInputValue("startDateTime"));
      if (!current) {
        this._setInputValue(
          "startDateTime",
          formatDateTimeLocal(defaults.start),
        );
      } else if (current <= now) {
        this._setInputValue(
          "startDateTime",
          formatDateTimeLocal(this._resolveDefaultStart(current, now)),
        );
      }
    }
    if (this._config.show_end_time) {
      if (force || !this._getInputValue("endDateTime")) {
        this._setInputValue("endDateTime", formatDateTimeLocal(defaults.end));
      }
    }
  }

  /**
   * Loads the plates with a running or upcoming reservation for a permit.
   *
   * `fresh` fetches from the provider; pass `false` after a write from a card,
   * whose service already refreshed the coordinator.
   */
  async _loadActivePlates(entryId: string, fresh = true): Promise<void> {
    if (!this._hass || !entryId) return;
    if (this._activeReservationsLoadedFor === entryId) return;
    this._activeReservationsLoadedFor = entryId;
    try {
      const hass = this._hass;
      const devices = await hass.callWS<DeviceEntry[]>({
        type: "config/device_registry/list",
      });
      const domainDevices = filterDomainDevicesForEntry(devices, entryId);
      const byPlate = new Map<string, Array<{ start: Date; end: Date }>>();
      const results = await Promise.allSettled(
        domainDevices.map((device) => fetchReservations(hass, device, fresh)),
      );
      let anyFailed = false;
      for (const [index, settled] of results.entries()) {
        if (settled.status === "rejected") {
          anyFailed = true;
          console.warn(
            `[city-visitor-parking] Could not load active plates for device ${domainDevices[index].id}:`,
            settled.reason,
          );
          continue;
        }
        const reservations = settled.value?.reservations;
        if (Array.isArray(reservations)) {
          for (const r of reservations) {
            const plate = normalizePlateValue(r.license_plate);
            const start = parseDateTimeValue(r.start_time);
            const end = parseDateTimeValue(r.end_time);
            if (!plate || !start || !end) continue;
            const existing = byPlate.get(plate) ?? [];
            existing.push({ start, end });
            byPlate.set(plate, existing);
          }
        }
      }
      // Only apply result if the entry hasn't changed while awaiting (P1).
      // Reset the loaded marker when any device failed so the next call retries (P2).
      if (this._activeReservationsLoadedFor === entryId) {
        this._activeReservationsByPlate = byPlate;
        if (anyFailed) {
          this._activeReservationsLoadedFor = null;
        }
      }
    } catch {
      // Reset loaded marker so a future call can retry (P2).
      this._activeReservationsLoadedFor = null;
      this._activeReservationsByPlate = new Map();
    }
    this._requestRender();
  }

  async _handleReservationEnded(event: Event): Promise<void> {
    const activeEntryId = this._getActiveEntryId();
    if (!this._hass || !activeEntryId) return;
    const detail = (
      event as CustomEvent<{
        device_id?: string | null;
      }>
    ).detail;
    const deviceId = (detail?.device_id ?? "").trim();
    if (deviceId && this._deviceId && deviceId !== this._deviceId) return;
    this._activeReservationsLoadedFor = null;
    // The end service refreshed the coordinator before it returned.
    await this._loadActivePlates(activeEntryId, false);
  }

  _getActiveEntryId(): string | null {
    return getConfigEntryId(this._config) || this._selectedEntryId;
  }
}

registerCustomCardWithTranslations(
  CARD_TYPE,
  CityVisitorParkingNewReservationCard,
  "name",
  "description",
);
