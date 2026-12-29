<h1 align="center">
  <img src="https://raw.githubusercontent.com/sir-Unknown/ha_City-Visitor-Parking/main/custom_components/city_visitor_parking/brand/icon@2x.png" alt="City Visitor Parking" height="80">
  <br>
  City Visitor Parking
  <br>
  <sub><span style="font-size: 0.7em;">Start and manage parking sessions for your visitors</span></sub>
</h1>

<p align="center">
  <sub>This integration is free and open source. If it saves you a trip to the parking portal, a beer is always appreciated! 🍺</sub>
</p>

<p align="center">
  <a href="https://github.com/sponsors/sir-Unknown">
    <img src="https://img.shields.io/badge/Buy%20me%20a%20beer-111111?style=for-the-badge&logo=buymeacoffee&logoColor=ffdd00" alt="Buy me a beer">
  </a>
</p>

<!-- ha-marketplace:exclude-start -->
<p align="center">
  <a href="https://my.home-assistant.io/redirect/config_flow_start/?domain=city_visitor_parking">
    <img src="https://my.home-assistant.io/badges/config_flow_start.svg" alt="Open your Home Assistant instance and start setting up City Visitor Parking.">
  </a>
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/marketplace_repository/?owner=sir-Unknown&repository=ha_City-Visitor-Parking&category=integration">
    <img src="https://my.home-assistant.io/badges/marketplace_repository.svg" alt="Open your Home Assistant instance and open this repository in the Marketplace.">
  </a>
</p>

> [!TIP]
> Looking for Dutch documentation? See the [Dutch README](README.nl.md) or the [wiki](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki)

<!-- ha-marketplace:exclude-end -->

## About this integration

With **City Visitor Parking**, you can manage visitor parking permits for supported Dutch municipalities.

In many Dutch cities, parking on the street is paid. Residents can often get a visitor parking permit from their municipality: they register the license plate of a visitor for the time of the visit, usually at a lower rate or from a yearly number of hours. You normally do this on the website or in the app of the municipality.

With this integration, you can:

- start, update, and stop a parking session
- quickly select a saved license plate
- choose the parking area for permits that cover several parking areas
- set a default parking area for each new-reservation card independently of the permit: select the permit in the card editor, then the zone or parking machine under **Defaults**
- in municipalities where the parking area only decides which paid parking hours apply: choose it per parking session too; Home Assistant remembers the parking area of each session it starts, and after a restart the default parking area applies to running sessions
- keep favorite parking areas, with their paid parking hours, for municipalities where you enter a parking area yourself (**Settings** → **Devices & services** → **City Visitor Parking** → **Configure**)
- instantly see whether parking is paid or free
- automate visitor parking with your own automations and scripts

This means you no longer have to manually log in to the municipal parking portal every time.

---

## Device and entity names

Each permit gets one device named `{municipality} - {permit ID}`, and its entity IDs start with that name. Some municipalities use long permit IDs. For shorter entity IDs, rename the device under **Settings** → **Devices & services** → **Devices** and choose to rename the entity IDs as well. Then update automations and dashboards that use the old entity IDs.

If your account has several permits, for example your own permit and one you were authorized on, setup asks which permit to add. Add the integration once per permit to use more than one. Each entry stays on its own permit; when that permit is no longer active, a repair appears instead of the integration switching to another permit.

---

## Important

> [!IMPORTANT]
> This integration is under active development. As a result, some features may occasionally stop working correctly, and new versions may introduce regressions.
>
> Always verify in the official parking portal that a session has been started, updated, or stopped correctly.
>
> The maintainer and contributors cannot be held responsible for incorrectly registered parking sessions or any resulting fines.
>
> This integration was developed largely with the help of AI agents, primarily ChatGPT and Claude.

---

## Screenshots

![City Visitor Parking](https://raw.githubusercontent.com/wiki/sir-Unknown/ha_City-Visitor-Parking/screenshots/card-reservering-twee-actief.png)

More screenshots: [wiki/en/Lovelace-Cards](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/lovelace-cards)

### Edit a favorite

On the new reservation card, select the favorite, change its name or license
plate, then select **Update favorite** if your provider supports that change.
Favorites with the same name are listed separately with their license plates.
To add a separate favorite, clear the selection first.

In Amsterdam, the new favorite is created before the old one is removed. If
the portal rejects the replacement, the old favorite stays. If the old one
cannot be removed, both may appear: check the list before trying again, and
remove the old one if the replacement is correct.

---

## Supported municipalities

The integration supports a growing number of Dutch municipalities and connects to their visitor parking systems.

| Letter | Municipality     | Portal                                                                                  |
| ------ | ---------------- | --------------------------------------------------------------------------------------- |
| **A**  | Amstelveen       | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
|        | Amsterdam        | [parkeervergunningen.amsterdam.nl](https://parkeervergunningen.amsterdam.nl/login-ssp)  |
|        | Apeldoorn        | [parkeren.apeldoorn.nl](https://parkeren.apeldoorn.nl/DVSPortal/)                       |
|        | Assen            | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
| **B**  | Bergen op Zoom   | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
|        | Bloemendaal      | [parkeren.bloemendaal.nl](https://parkeren.bloemendaal.nl/DVSPortal/)                   |
|        | Breda            | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
| **D**  | Delft            | [vergunningen.parkerendelft.com](https://vergunningen.parkerendelft.com/DVSPortal/)     |
|        | Den Haag         | [parkerendenhaag.denhaag.nl](https://parkerendenhaag.denhaag.nl/)                       |
|        | Deventer         | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
|        | Doetinchem       | [parkeren.buha.nl](https://parkeren.buha.nl/DVSPortal/)                                 |
|        | Dordrecht        | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
| **E**  | Eindhoven        | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
|        | Emmen            | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
|        | Etten-Leur       | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
| **G**  | Gorinchem        | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
|        | Groningen        | [aanvraagparkeren.groningen.nl](https://aanvraagparkeren.groningen.nl/DVSPortal/)       |
| **H**  | Haarlem          | [parkeren.haarlem.nl](https://parkeren.haarlem.nl/DVSPortal/)                           |
|        | Hardenberg       | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
|        | Harderwijk       | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
|        | Harlingen        | [parkeervergunningen.harlingen.nl](https://parkeervergunningen.harlingen.nl/DVSPortal/) |
|        | Heemstede        | [parkeren.heemstede.nl](https://parkeren.heemstede.nl/DVSPortal/)                       |
|        | Heerenveen       | [parkeren.heerenveen.nl](https://parkeren.heerenveen.nl/DVSPortal/)                     |
|        | Heerlen          | [parkeren.heerlen.nl](https://parkeren.heerlen.nl/DVSPortal/)                           |
|        | Hengelo          | [parkeren.hengelo.nl](https://parkeren.hengelo.nl/DVSPortal/)                           |
|        | 's-Hertogenbosch | [parkeren.s-hertogenbosch.nl](https://parkeren.s-hertogenbosch.nl/DVSPortal/)           |
|        | Hoorn            | [parkeren.hoorn.nl](https://parkeren.hoorn.nl/DVSPortal/)                               |
| **K**  | Katwijk          | [parkeren.katwijk.nl](https://parkeren.katwijk.nl/DVSPortal/)                           |
| **L**  | Leiden           | [parkeren.leiden.nl](https://parkeren.leiden.nl/DVSPortal/)                             |
| **M**  | Maastricht       | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
|        | Middelburg       | [parkeren.middelburg.nl](https://parkeren.middelburg.nl/DVSPortal/)                     |
| **N**  | Nijmegen         | [parkeerproducten.nijmegen.nl](https://parkeerproducten.nijmegen.nl/DVSPortal/)         |
|        | Nissewaard       | [parkeren.nissewaard.nl](https://parkeren.nissewaard.nl/DVSPortal/)                     |
| **O**  | Oldenzaal        | [parkeren.oldenzaal.nl](https://parkeren.oldenzaal.nl/DVSPortal/)                       |
|        | Oosterhout       | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
|        | Oss              | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
| **R**  | Rijswijk         | [parkeren.rijswijk.nl](https://parkeren.rijswijk.nl/DVSPortal/)                         |
|        | Roermond         | [parkeren.roermond.nl](https://parkeren.roermond.nl/DVSPortal/)                         |
|        | Roosendaal       | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
|        | Rotterdam        | [bezoek.rotterdam.nl](https://bezoek.rotterdam.nl/)                                     |
| **S**  | Sittard-Geleen   | [parkeren.sittard-geleen.nl](https://parkeren.sittard-geleen.nl/DVSPortal/)             |
|        | Sluis            | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
|        | Smallingerland   | [parkeren.smallingerland.nl](https://parkeren.smallingerland.nl/DVSPortal/)             |
|        | Súdwest-Fryslân  | [parkeren.sudwestfryslan.nl](https://parkeren.sudwestfryslan.nl/DVSPortal/)             |
| **T**  | Terneuzen        | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
|        | Tiel             | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
| **V**  | Veenendaal       | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
|        | Veere            | [parkeren.veere.nl](https://parkeren.veere.nl/DVSPortal/)                               |
|        | Venlo            | [parkeren.venlo.nl](https://parkeren.venlo.nl/DVSPortal/)                               |
|        | Vlaardingen      | [mijn.2park.nl](https://mijn.2park.nl/)                                                 |
|        | Vlissingen       | [parkeren.vlissingen.nl](https://parkeren.vlissingen.nl/DVSPortal/)                     |
| **W**  | Waadhoeke        | [parkeren.waadhoeke.nl](https://parkeren.waadhoeke.nl/DVSPortal/)                       |
|        | Waalwijk         | [parkeren.waalwijk.nl](https://parkeren.waalwijk.nl/DVSPortal/)                         |
|        | Weert            | [parkeerloket.weert.nl](https://parkeerloket.weert.nl/DVSPortal/)                       |
| **Z**  | Zaanstad         | [parkeren.zaanstad.nl](https://parkeren.zaanstad.nl/DVSPortal/)                         |
|        | Zevenaar         | [parkeren.zevenaar.nl](https://parkeren.zevenaar.nl/DVSPortal/)                         |
|        | Zutphen          | [parkeren.zutphen.nl](https://parkeren.zutphen.nl/DVSPortal/)                           |
|        | Zwolle           | [parkeerloket.zwolle.nl](https://parkeerloket.zwolle.nl/DVSPortal/)                     |

**Amsterdam:** sign in with the _meldcode_ as username and the _pincode_ as password, the codes you use on [Mijn Parkeren](https://parkeervergunningen.amsterdam.nl/login-ssp). Both are on your permit page in Mijn Parkeren after you log in with DigiD or eHerkenning.

---

## Is your municipality missing?

If your municipality is not listed yet, you can request support through GitHub Issues:

- [Request support](https://github.com/sir-Unknown/ha_City-Visitor-Parking/issues/new)

Adding support for a new municipality requires active collaboration. You may be asked to:

- provide diagnostic logging
- give temporary access to your parking portal account for investigation

More information:

- [Add municipalities (EN)](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/add-municipalities)
- [Gemeenten toevoegen (NL)](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/gemeenten-toevoegen)

---

## Documentation

### English

- [Home](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/Home)<!-- ha-marketplace:exclude-start -->
- [Installation](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/Installation)<!-- ha-marketplace:exclude-end -->
- [Configuration](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/Configuration)
- [Lovelace Cards](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/Lovelace-Cards)
- [Services](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/Services)
- [Blueprints](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/Blueprints)
- [Troubleshooting](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/Troubleshooting)
- [Privacy](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/Privacy)
- [Examples](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/Examples)

### Nederlands

- [Home](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/Home)<!-- ha-marketplace:exclude-start -->
- [Installation](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/Installatie)<!-- ha-marketplace:exclude-end -->
- [Configuration](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/Configuratie)
- [Services](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/Diensten)
- [Troubleshooting](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/Probleemoplossing)
- [Examples](https://github.com/sir-Unknown/ha_City-Visitor-Parking/wiki/Voorbeelden)

### Library

- [pyCityVisitorParking](https://github.com/sir-Unknown/pyCityVisitorParking)
- [README](https://github.com/sir-Unknown/pyCityVisitorParking#readme)
- [PyPI: pycityvisitorparking](https://pypi.org/project/pycityvisitorparking/)
