/** Regressions for selecting and editing favorites on the reservation card. */
import { describe, expect, it } from "vitest";
import { buildFavoriteOptions, getFavoriteAction } from "./helpers";
import type { FavoriteItem, FavoriteUpdateField } from "./types";

const original = { id: "old", name: "Visitor", license_plate: "AA12BB" };
const namesake = { id: "other", name: "Visitor", license_plate: "AA12DD" };
const favorites: FavoriteItem[] = [original, namesake];
const updateFields: FavoriteUpdateField[] = ["license_plate", "name"];

describe("reservation card favorites", () => {
  it("keeps same-name favorites separately selectable", () => {
    expect(buildFavoriteOptions(favorites)).toEqual([
      { value: "id:old", label: "Visitor (AA12BB)" },
      { value: "id:other", label: "Visitor (AA12DD)" },
    ]);
  });

  it("updates the selected ID after a plate edit instead of adding a favorite", () => {
    expect(
      getFavoriteAction(favorites, original, updateFields, "AA12CC", "Visitor"),
    ).toEqual({
      kind: "update",
      data: { favorite_id: "old", license_plate: "AA12CC" },
    });
  });

  it("updates just the name when the plate is unchanged", () => {
    expect(
      getFavoriteAction(favorites, namesake, updateFields, "AA-12-DD", "Guest"),
    ).toEqual({
      kind: "update",
      data: { favorite_id: "other", name: "Guest" },
    });
  });

  it("does not offer a write for an unsupported edit or an existing replacement", () => {
    expect(
      getFavoriteAction(favorites, original, [], "AA12CC", "Visitor"),
    ).toBeNull();
    expect(
      getFavoriteAction(favorites, original, updateFields, "AA12DD", "Visitor"),
    ).toBeNull();
  });

  it("adds a namesake only without a selection and removes the unchanged selection by ID", () => {
    expect(
      getFavoriteAction(
        favorites,
        undefined,
        updateFields,
        "AA12CC",
        "Visitor",
      ),
    ).toEqual({
      kind: "add",
      data: { license_plate: "AA12CC", name: "Visitor" },
    });
    expect(
      getFavoriteAction(favorites, namesake, updateFields, "AA12DD", "Visitor"),
    ).toEqual({
      kind: "remove",
      data: { favorite_id: "other" },
    });
  });
});
