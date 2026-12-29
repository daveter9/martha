# Design

## Doel
Home Assistant (Container) in Docker op een pc met Ubuntu Server 26.04 LTS ("resolute"),
amd64. De installatie moet volledig offline kunnen. In gebruik mag Home Assistant wel
internet gebruiken als dat er is, maar hij moet ook zonder internet blijven werken.

## Design constraints

| # | Constraint | Gevolg |
|---|---|---|
| C1 | **Installatie werkt volledig offline** op de doel-pc. | Alles (OS, packages, image) staat in de repo en op de USB-stick. Geen enkele installatie- of updatestap op de doel-pc mag netwerk nodig hebben. |
| C1a | **In gebruik mag HA internet gebruiken, maar heeft het niet nodig.** | Niets blokkeert uitgaand verkeer (geen firewall, `network_mode: host`). HA start en draait lokaal ook zonder internet; integraties die een cloud nodig hebben (weer, updatecheck, HACS, Nabu Casa e.d.) werken dan niet, dat is geaccepteerd. Achteraf een kabel insteken moet werken (zie *Bekabeld netwerk achteraf*). |
| C2 | **Binaries staan in de repo.** | ISO, Rufus, `.deb`'s en image-blobs gaan via Git LFS (`.gitattributes`). |
| C3 | **De voorbereidingsmachine is Windows, zonder Docker.** | `download.ps1` en `make-usb.ps1` zijn PowerShell 5.1. Het image wordt zonder Docker van de registry gehaald (registry-API, dan een OCI layout). apt-dependencies worden in PowerShell opgelost. |
| C4 | **Doel-OS is Ubuntu Server 26.04, amd64.** | De bundle is gekoppeld aan suite `resolute`; `install.sh` weigert een andere release. |
| C5 | **Twee installatieroutes**: (A) autoinstall vanaf USB, (B) `install.sh` op een bestaande, lege server-installatie. | Eén `install.sh` voor beide routes. Route A roept hem aan via een first-boot-service. |
| C6 | **Alleen de containers Home Assistant en TimescaleDB, en apart daarvan Immich** (verzoek van de gebruiker, 2026-12-29). | Immich is een eigen compose-project en een uitzondering op C1 (zie *Foto's bekijken: Immich*). TimescaleDB is sinds ADR-001 de opslag van Recorder en LTSS. Geen MQTT/Zigbee2MQTT enzovoort. Later toe te voegen in `host/docker-compose.yml` en `download.ps1`. Zigbee loopt daarom via HA's ingebouwde ZHA (zie *Zigbee (ZHA)*). |
| C7 | Rufus-stick in **ISO-mode, FAT32**. | Stick blijft beschrijfbaar voor `autoinstall.yaml` en de bundle. Geen bestand mag groter zijn dan 4 GB (grootste is nu ~1,3 GB `casper/*.squashfs`). |
| C8 | **Paden van de bundle zonder spaties** op de doel-pc. | Een apt `file:`-URI met spaties werkt niet. `install.sh` controleert dit. |
| C9 | Git-host is **GitHub** (`daveter9/martha`). **GitHub LFS staat max. 2 GB per bestand toe** (Free/Pro). | De ISO (2,8 GB) staat in delen van 1,5 GB in LFS (`*.iso.001`, `.002`) plus `*.iso.sha256` (officiële Ubuntu-checksum, geverifieerd op 2026-10-05). `0. install os/iso.ps1 -Join` zet hem weer in elkaar en controleert de hash; de `.iso` zelf is gitignored. |
| C10 | De **InRelease-bestanden moeten byte-identiek** blijven (GPG-handtekening). | `offline/apt/dists/** -text` in `.gitattributes`, dus geen regeleinde-conversie. |
| C11 | Scripts voor de doel-pc hebben **LF-regeleinden** nodig. | `eol=lf` voor `*.sh`, `*.service`, `*.yml`, `*.yaml` en `bundle.env`. |
| C12 | De Home Assistant-layers zijn **zstd**-gecomprimeerd. | Docker ≥ 23 nodig; docker.io 29 voldoet. |
| C13 | Op de Windows-machine is **Git for Windows** nodig (met Git LFS). | `make-usb.ps1` gebruikt de `openssl.exe` daaruit voor de wachtwoord-hash. |
| C14 | Werkafspraken en beslissingen staan **in de repo**, niet in een lokaal geheugen. | `CLAUDE.md` (werkafspraken) en dit bestand. |
| C18 | Een deploy **raakt de database nooit, behalve via het idempotente schema**. | `deploy.ps1` schrijft host-bestanden en de setup-scripts schrijven hun packages, helpers en dashboards; de data blijft staan. Raakt een deploy `host/db/` of een setup-script, dan komt er eerst ook een `pg_dump`. Config en database worden los van elkaar teruggezet (`martha-ha restore`, `restore-db`). |
| C19 | **Vóór elke deploy een back-up van de config, gekoppeld aan de commit**, en niets verdwijnt zonder retentiebeleid (keuze van de gebruiker, 2026-10-30). | `martha-ha backup <commit>` maakt een snapshot van de hele config-map; `martha-ha restore <commit>` zet die terug. Config-back-ups blijven **altijd**; database-dumps (elke nacht, plus vóór een deploy die de database raakt) **30 dagen**. Onder 5 GB vrij breekt een back-up af, en daarmee de deploy. De back-ups staan **alleen lokaal** op martha's eigen schijf: ze beschermen **niet tegen schijfuitval**. |
| C21 | **HA installeert in gebruik geen Python-pakketten van internet.** | Requirements van custom integrations die niet in het HA-image zitten, staan als wheels in de bundle (`offline/wheels`). `install.sh` installeert ze met de `uv` van het image zelf, zonder netwerk, in `/opt/homeassistant/pydeps` (via `PYTHONPATH` in de container). Geen HACS. |
| C22 | **Geen SQLite meer voor de Recorder.** | De Recorder gebruikt PostgreSQL. `install.sh` hernoemt een oude `home-assistant_v2.db` naar `*.retired` en breekt af als HA toch een SQLite-database aanmaakt. |
| C23 | **De repo is publiek: code van anderen zonder licentie komt er niet in.** | Zo'n code (nu: Grott) haalt `download.ps1` alleen naar de lokale bundle, en staat in `.gitignore`. Code met een licentie (LTSS, MIT) mag wel in de repo. |
| C24 | **In HA staat alleen wat de gebruiker bewust heeft toegevoegd** (keuze van de gebruiker, 2026-10-19). | Geen `default_config`: `configuration.yaml` noemt alleen `frontend`, `energy`, `history`, `logbook`, `mobile_app` en `webhook`. Geen ontdekking (zeroconf, ssdp, dhcp, usb, Bluetooth), cloud, spraak, media, Sun of go2rtc. Integraties uit de onboarding (Shopping list, Radio Browser, Google Translate), de via het netwerk gevonden Sonos One, het Kaart-dashboard, de voorbeeld-blueprints (lege mappen met `.keep`, anders zet HA ze terug) en de standaardruimtes zijn verwijderd. Een integratie die een gevraagde functie nodig heeft (Met.no voor de buitentemperatuur, Nord Pool voor de marktprijs) blijft. **Uitzondering** (keuze van de gebruiker, 2026-10-30): HomeKit Device voor de thermostaat laadt zeroconf (mDNS) mee; zie *Thermostaat*. **Uitzondering** (2026-12-04, gevolg van het verzoek van de gebruiker om de Zigbee-stick aan te sluiten): ZHA heeft `usb` als vaste afhankelijkheid, dus USB-ontdekking draait; die vindt alleen de stick zelf, en die melding vervalt zodra ZHA die stick gebruikt; zie *Zigbee (ZHA)*. |
| C25 | **Dashboards per domein, niet per bron** (keuze van de gebruiker, 2026-10-19). | Drie dashboards: **Elektriciteit** (`/huis-elektriciteit`: de stroommeter en de tabs van de zonnepanelen), **Verwarming** (`/huis-verwarming`: gas en de vergelijking met de warmtepomp) en **Tapwater** (`/huis-tapwater`: gas voor warm water). Tapwater heeft het overzicht: de tabel *Nu*, *Dag*, *Week*, *Maand* (`m³`, `€`), dan onder één datumkiezer eerst *Tapwater per uur* in liters (verzoek van de gebruiker, 2026-11-16; liters op de temperatuur van het boilervat, zie *Boilervat*) en daarna *Gas voor tapwater per uur* (verzoek van de gebruiker, 2026-11-11), en sinds 2026-11-16 knoppen naar de pagina's *Boilervat* en *Berekening* (zie *Boilervat*). De instellingen van de herkenning staan daardoor niet meer op een pagina. HA eist een streepje in de URL. `host/ha/dashboards.py` bouwt ze alle drie opnieuw uit wat geïnstalleerd is; elk setup-script roept het aan, en de kaarten staan in `views()` naast de sensoren in elk script. Een nieuw onderdeel krijgt een plek in een domein, niet een eigen dashboard. **Progressive disclosure** (verzoek van de gebruiker): geen tabbalk; een dashboard met meer pagina's opent op een *overzicht* (titel, verbruik nu en vandaag, een knop per pagina) en de pagina's zijn subviews met een terugpijl, net zoals Thuis naar de dashboards leidt. Ook een dashboard met één pagina (Tapwater) opent op een overzicht. Op Thuis (drie kolommen: knop met daaronder *Nu* en *Vandaag*, elk met verbruik en kosten onder elkaar, bv. 0,17 kW / 0,05€/u) en op elk overzicht (dezelfde blokken naast elkaar; onderaan het blok *Nu* klein hoe lang de meting erachter geleden is: stroom = laatste telegram, gas = laatste verandering van de gasmeter, want die verandert alleen bij verbruik) staan het verbruik **en de kosten** nu en vandaag (`heat_home()`, contractprijzen zonder vaste kosten; stroom nu = vermogen x tarief van nu, in €/u). De blokken heten *Nu*, *Dag*, *Week* en *Maand* (verzoek van de gebruiker, 2026-10-30); op het overzicht van Elektriciteit staan ze als **één tabel** met de periodes als kolommen, de eenheden één keer vooraan de rij (`kWh`, `€`) en linksboven hoe lang de meting achter *Nu* geleden is, gecentreerd (`now_table()`, `TABLES`); Verwarming en Tapwater net zo, met `m³` en `€` en alleen *Nu* en *Dag*; de eerste sectie van een pagina heet *Deze dag*. De overzichten tonen daarnaast ook *Week* (vanaf maandag) en *Maand* (verzoek van de gebruiker, 2026-10-30; eerst alleen Elektriciteit, daarna ook Verwarming en Tapwater): stroom = meterstanden nu min aan het begin van de periode, met de tarieven van nu; het stroom*gebruik* (de kWh-rij en *Nu*, ook op Thuis) telt ook de zonnestroom die het huis zelf gebruikt, ongeacht waar de stroom vandaan komt (verzoek van de gebruiker, 2026-11-11): *Nu* = vermogen van het net + vermogen van de omvormer − teruglevering, de periodes plus `self_use` uit `solar_1d`; de kosten blijven die van de inkoop van het net; onder de kWh-rij staan *uit net* (`heat_home_import_*`) en *uit pv* (`solar_home_self_*`, hetzelfde als *naar huis* op Zonnepanelen; verzoek van de gebruiker, 2026-11-11), elk met op een nieuwe regel het aandeel in het gebruik tussen haakjes (ook *naar net* en *naar huis* op Zonnepanelen, als aandeel van de opwek; `share_of()`); gas = de som van de dagen in `heat_1d`; Thuis blijft bij *Nu* en *Dag*. Bij Elektriciteit staat op Thuis in *Nu* eerst het bruto gebruik van het huis, dan `pv … kW` (de opwek) en dan de kosten per uur, netto: (vermogen van het net − teruglevering) × de kWh-prijs van nu, en in *Dag* onder het totaal in kWh `94% net` en `6% pv` (aandeel in het gebruik) en dan de kosten (verzoek van de gebruiker, 2026-11-11; `more` en `under_use` van `now_today()`). Op Thuis staat hoe lang de laatste meting geleden is helemaal onderaan elk vak, onder *Dag* (`age_last`); de blokken worden met lege regels even lang gemaakt, zodat dat in alle vakken op dezelfde hoogte staat (`pad`). Bij een verdeling (net/pv, naar net/naar huis) is het laatste percentage 100 min de andere, zodat ze altijd optellen tot 100%. Onder de blokken van Elektriciteit staat de stroom nu, waar vandaan en waar heen, in een **eigen kaart** (`host/ha/www/martha-power-flow.js`, keuze van de gebruiker, 2026-10-30): HA's power-sankey toont altijd *Niet getraceerd verbruik* en heeft geen optie om dat te verbergen, en kantelt op een telefoon naar boven-naar-beneden. De eigen kaart toont alleen net en zonnepanelen → woning en teruglevering, **altijd van links naar rechts** (ook op een telefoon). Zolang de omvormer niet gekoppeld is, toont hij bij teruglevering toch de zonnepanelen, met de teruglevering als ondergrens (*Zonnepanelen ≥ …*, *Woning ≥ …*) en een regel dat alleen de teruglevering bekend is (verzoek van de gebruiker, 2026-11-11: de panelen leveren sinds die dag). Er is net zo'n kaart voor gas (`host/ha/www/martha-gas-flow.js`, verzoek van de gebruiker, 2026-11-16): *Gas* links, *Verwarming* (rood) en *Tapwater* (cyaan) rechts, in m³/u nu (`heat_home_space_now`, `heat_home_dhw_now`: het gemiddelde van het afgelopen kwartier, verdeeld zoals de herkenning koos). **Beide kaarten staan sinds 2026-11-16 op Thuis en niet meer op de overzichten, elk met zijn knoppen er direct onder, zonder tussenpagina** (verzoek van de gebruiker, 2026-11-16: op de hoofdpagina, grafieken niet dubbel; eerst waren de kaarten klikbaar naar het overzicht van Elektriciteit en een pagina Gas, die is weer weg). Onder de stroomkaart (titel *Elektriciteit*) staan de knoppen *Levering* en *Gebruik woning* (*Instellingen* staat sinds 2026-11-17 op Levering), direct naar die pagina's; hun terugpijl gaat naar Thuis. Het overzicht van Elektriciteit bestaat nog alleen voor de zijbalk. Onder de gaskaart (titel *Gas*) staan de knoppen *Gas* (links) naar de pagina Gas van Verwarming en *Verwarming* en *Tapwater* naar die dashboards (verzoek van de gebruiker, 2026-11-17; eerst op het overzicht van Verwarming; de terugpijl gaat naar Thuis; `START_PAGES`). Onder *Gasverbruik* stond op dezelfde datumkiezer de grafiek *Kosten* in € (sinds 2026-11-17 weer weg, verzoek van de gebruiker: de euro's staan naast de titel van *Gasverbruik*; `martha:gas_cost` wordt nog geschreven) (verzoek van de gebruiker, 2026-11-17; framboos `#c2185b`): de externe statistiek `martha:gas_cost`, per heel uur de m³ × de gasprijs van elke minuut uit `heat_1m`, die `boiler.py` bij elk nieuw uur opnieuw schrijft; het lopende uur staat er dus nog niet in. Die pagina heeft de titel *Gas* (eerst *Gasmeter*) en onderaan de gasprijs van het contract (`input_number.heat_gas_price`, eerst op *Instellingen* van Verwarming; verzoek van de gebruiker, 2026-11-17). De drie kolommen met een knop per dashboard en het gebruik nu en vandaag zijn van Thuis weg (wat elders in dit document over die kolommen staat, geldt niet meer) (`write_start()` met groepen van een kaart en knoppen). Thuis heeft geen titel meer boven de kaarten (verzoek van de gebruiker, 2026-11-16); de locatienaam is nog wel de naam van het dashboard. De kaarten zijn laag (titel klein, links; rechts daarvan op dezelfde regel de leeftijd van de meting; de stroom zelf 4:10, na een eerste versie van 3:10 die ruimte overliet), zodat beide kaarten en alle knoppen op een iPhone SE in één oogopslag passen (verzoek van de gebruiker, 2026-11-17). Rechts naast de titel staat klein hoe lang de laatste meting geleden is, zoals in de tabellen (verzoek van de gebruiker, 2026-11-16; `age` en `age_attribute` in de kaarten, elke seconde bijgewerkt): stroom = het laatste telegram (`last_reported`), gas = de laatste verandering van de gasmeter (`last_changed`). `install.sh` zet hem in `/config/www/martha/`; `dashboards.write_resource()` registreert hem als Lovelace-resource met een hash in de URL, zodat browsers een nieuwe versie laden. HA serveert `/local` alleen als `www` bestond bij het starten: de eerste keer is een herstart nodig. De titel van Thuis is de locatienaam van HA, zodat het adres niet in de repo staat. De bovenbalk van HA blijft staan (keuze van de gebruiker, 2026-10-19): verbergen kan alleen met de plugin kiosk-mode, en dat is niet gewenst. De pagina **Gebruik woning** (vervangt *Meter*, verzoek van de gebruiker, 2026-10-30) toont alleen de grafiek *Gebruik* met een datumkiezer (standaard vandaag; verzoek van de gebruiker, 2026-11-13, eerst deze week): het gebruik van de woning ongeacht waar de stroom vandaan komt, als één blauwe reeks zonder onderscheid tussen pv en net (`solar_total_use`, statistieken aangevuld uit `solar_1m`; verzoek van de gebruiker, 2026-11-16; de verdeling *PV*/*Net* staat sindsdien als *Gebruik woning* op Zonnepanelen); bij een dag een schakelaar *5 min | uur* rechtsboven, standaard per uur (verzoek van de gebruiker, 2026-11-14; zie *Opwek*); daaronder *Vermogen*, het bruto gebruik als blauwe lijn (`heat_home_elec_power`, op dezelfde datumkiezer; verzoek van de gebruiker, 2026-11-13), altijd per 5 minuten, de kleinste periode van HA's statistieken (verzoek van de gebruiker, 2026-11-16). De pagina **Gas** op Verwarming net zo: *Gasverbruik* met een datumkiezer (standaard vandaag), de staven gesplitst in verwarming en tapwater; *Gas verdeeld* is weg (verzoek van de gebruiker, 2026-11-17). Tapwater is het overzicht met zijn tabel en daaronder *Tapwater per uur* (liters) en *Gas voor tapwater per uur* met één datumkiezer (standaard vandaag), zonder de pagina *Gas*, met knoppen naar *Boilervat* en *Berekening*. Op Verwarming staan *Kosten*, *Prognose* en *Aannames* niet meer (verzoek van de gebruiker, 2026-11-11). Deze pagina's wijken af van de vaste indeling hieronder. `write_energy()` vult nog steeds HA's Energie-instellingen: het net per tarief met het vermogen nu, en de zonnepanelen zodra de omvormer gekoppeld is. **Sinds 2026-11-17 hebben de pagina's geen titel meer en is de terugknop paginabreed, onder de knoppen van de pagina, of anders onder de eerste grafiek, of bovenaan een pagina zonder knoppen en grafieken (verzoek van de gebruiker; `titled()`, `HEADINGS` wordt niet meer getoond; wat hieronder over titels en de terugknop naast de titel staat, geldt niet meer).** Naast elke paginatitel stond een terugknop (naar het overzicht, of vanaf een overzicht of een dashboard met één pagina naar Thuis); daarvoor zijn alle pagina's sections-views (`titled()`). De terugknop en de titel staan in dezelfde sectie als de eerste volle-breedte sectie, zodat er geen sectie-afstand tussen de titel en de tabel zit (verzoek van de gebruiker, 2026-11-11). **Vaste indeling** (verzoek van de gebruiker): elke pagina begint met een titel die zegt wat erop staat (`HEADINGS`), zonder ondertitel (verzoek van de gebruiker, 2026-11-11); een pagina met gebruik en kosten volgt `dashboards.page()`: *Vandaag* (eerst wat er nu gebeurt), dan *Deze week*, *Deze maand*, *Dit jaar* (hoe verder naar beneden, hoe langer het bereik), elk met de totalen van die kalenderperiode en een grafiek, en *Details* onderaan. Een periodekiezer is er niet meer. **Startscherm** (`/lovelace`, het standaardpaneel voor iedereen via `default_panel`; sinds HA 2026 telt dat alleen als `lovelace` een eigen dashboardvermelding is, die HA bij een herstart maakt uit de oude standaardconfig, dus de eerste keer herstart `write_start` HA): per dashboard een knop met daaronder het verbruik **nu** en **vandaag** (`heat_home()`: stroom = meterstanden nu min middernacht; gas nu = gemiddelde van het afgelopen kwartier in m³/u, omdat de gasmeter per 5 minuten meldt; gas vandaag uit `heat_1d`); HA's gegenereerde Thuis-scherm (weer, apparaten) is niet meer de start. **Zijbalk** van de eigenaar: Energie, Activiteit, Geschiedenis, Media en Thuis verborgen (`hiddenPanels`; per gebruiker in HA). Die integraties blijven geladen: de grafieken hebben `history` nodig. |
| C26 | **Gas en kosten apart voor verwarming en tapwater** (verzoek van de gebruiker, 2026-10-19). | Per minuut staat het tapwaterdeel in `heat_1m` (`cv_cost_dhw`, `wp_cost_dhw`, ook tegen marktprijs, en `wp_kwh_dhw`); verwarming is het totaal min tapwater. CV-ketel: het gas voor warm water maal de gasprijs. Warmtepomp: warm water / COP bij de tapwatertemperatuur; het zonne-overschot en dus de stroomkosten worden naar verhouding van de kWh verdeeld. **Vaste kosten** (gasaansluiting, onderhoud) horen bij geen van beide: totaal = verwarming + tapwater + vast. Zichtbaar op Verwarming → *Kosten*, op Tapwater, per dag (`heat_split_days`, laatste 14 dagen) en per jaar (`year_split`). De nieuwe sensoren hebben pas statistieken vanaf 2026-10-19; de dagtabel rekent uit `heat_1d` en toont ook de dagen ervoor. |
| C27 | **Vaste, unieke kleuren in alle grafieken** (verzoek van de gebruiker, 2026-11-13; uniek voor de hele applicatie sinds 2026-11-16). | Elke reeks heeft een eigen kleur, echt anders, geen tint (verzoek van de gebruiker, 2026-11-16; eerst kregen twee reeksen van één soort twee tinten), en dezelfde reeks heeft op elke pagina dezelfde kleur. Gas is groen; verwarming en tapwater hebben elk een eigen kleur. Net (uit het net) grijs `#9e9e9e`; tarieven dal bruin `#795548` en normaal blauwgrijs `#546e7a`; opwek pv geel `#fdd835`; pv naar het huis (*PV*, *Naar het huis*) limoen `#c0ca33`; naar het net (*Naar het net*, *Teruglevering*) teal `#00897b`; gebruik van het huis blauw `#1e88e5`; batterij opladen roze `#e91e63`, ontladen paars `#8e24aa`, lading indigo `#3949ab`, kosten van de batterij magenta `#d500f9`, netto winst lichtgroen `#7cb342`; *Zonder batterij* bij *Piekvermogen uit het net* lentegroen `#00c853` (naast *Met batterij* in grijs); gas groen `#43a047`, gas voor verwarming rood `#e53935`, gas voor tapwater cyaan `#00acc1`, gaskosten framboos `#c2185b`; tapwater in liters donkerblauw `#1565c0`; warmtevraag dieporanje `#f4511e`; boilervat: naar het vat oranje `#fb8c00`, uit het vat orchidee `#ab47bc`, warm water in het vat olijf `#9e9d24`; thermostaat: huidige temperatuur amber `#ffb300`, doeltemperatuur dieppaars `#5e35b1`, buiten lichtblauw `#039be5`; de kamers met een radiatorkraan, op volgorde van hun naam, in hun thermostaatkaart tijdens het stoken (verzoek van de gebruiker, 2026-12-07; hun grafiek boven de kaart is HA's eigen, met HA's kleuren, keuze van de gebruiker): mint `#1de9b6`, koraal `#ff8a80`, zand `#d4b483`, lavendel `#b39ddb`, bordeaux `#880e4f`, chartreuse `#aeea00` (een kraan erbij kan de kleuren van de kamers na hem verschuiven; vanaf de zevende kraan de standaardkleuren). De waarden staan in `COLORS` in `host/ha/dashboards.py` (dat controleert dat ze uniek zijn); de eigen kaarten (`host/ha/www/*.js`) gebruiken dezelfde. Een nieuwe reeks krijgt een nieuwe, eigen kleur. |

## Architectuurbeslissingen

### Docker: `docker.io` uit Ubuntu (niet Docker CE, niet Podman)
Ubuntu 26.04 levert `docker.io` 29.1.3 en `docker-compose-v2` 2.40.3 (gecontroleerd op
2026-10-05). Dat is actueel genoeg. Podman was het alternatief geweest als docker.io te
oud was. Voordeel: de packages komen uit hetzelfde Ubuntu-archief, met dezelfde signing keys.

### Offline packages: gedeeltelijke, *gesigneerde* Ubuntu-mirror
`download.ps1` haalt de originele `InRelease`- en `Packages.gz`-bestanden op van
`resolute`, `resolute-updates` en `resolute-security` (main en universe). Daarnaast
alleen de `.deb`'s van `docker.io` en `docker-compose-v2` plus hun volledige
dependency-closure (Depends en Pre-Depends, geen Recommends), en wel de hoogste versie
over alle pockets, net als apt.
Op de doel-pc gebruikt `install.sh` die map als apt-bron, met
`Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg`. **apt controleert dus
zelf** de handtekening, de index-hashes en de `.deb`-hashes. De Windows-machine hoeft
niet vertrouwd te worden: GPG-verificatie gebeurt op de doel-pc met diens eigen keyring.
apt draait met tijdelijke sources, lists en cache, zodat de apt-configuratie van het
systeem niet verandert. `Check-Valid-Until=false`, zodat een oudere bundle blijft werken.
De mirror bevat alleen `Packages`-indexen. De index-targets voor command-not-found (`CNF`)
en AppStream (`DEP-11`) staan daarom uit; anders faalt `apt-get update` op Ubuntu Server
(gevonden bij de eerste echte installatie, 2026-10-06).

*Bekend risico:* de closure is berekend zonder te weten wat er al op de doel-pc staat.
apt upgradet een geïnstalleerde dependency alleen als een versie-eis dat afdwingt. Is
die nieuwere versie strikt gekoppeld aan een package dat niet in de bundle zit (bijvoorbeeld
`libsystemd0` en `systemd`), dan faalt `apt-get install` met een duidelijke melding. De
oplossing is dat package toevoegen via `download.ps1 -Packages docker.io,docker-compose-v2,avahi-daemon,<extra>`.
Met de 26.04.1-ISO en de bundle van 2026-10-05 is dat in de praktijk nog niet getest
op echte hardware.

### Container-image: OCI layout, op versie vastgepind
`download.ps1` haalt alleen het `linux/amd64`-manifest van
`ghcr.io/home-assistant/home-assistant` op en controleert alle blobs op digest.
`stable` wordt omgezet naar het echte versienummer (label
`org.opencontainers.image.version`), dat in `offline/bundle.env` komt te staan. Het
geheel wordt opgeslagen als OCI image layout (map, geen tar), zodat blobs die over
versies heen gelijk blijven niet dubbel in LFS komen. `install.sh` laadt het met
`tar | docker load`. Compose heeft `pull_policy: never`.
Het TimescaleDB-image (Docker Hub) gaat op dezelfde manier, naar `offline/images/timescaledb`,
met een vaste tag (`-TimescaleVersion`). Het token wordt per registry opgehaald via de
standaard `WWW-Authenticate`-challenge.

### Home Assistant-container
`network_mode: host` (nodig voor discovery: mDNS, SSDP en DHCP), `privileged: true`
(USB-sticks, Bluetooth), `/run/dbus` read-only. `/dev/serial` van de host is read-only
gemount (2026-12-04): privileged kopieert bij de start alleen de device nodes (`ttyUSB*`),
niet de `by-id`-symlinks van udev, en met twee USB-seriële adapters (P1-kabel, Zigbee-stick)
kan de `ttyUSB`-nummering per boot wisselen. De symlinks zijn relatief (`../../ttyUSB1`) en
wijzen in de container dus naar de eigen nodes. Een stick die wordt aangesloten terwijl HA
draait, ziet HA pas na een herstart van de container. De config staat in
`/opt/homeassistant/config`. `restart: unless-stopped`, dus Docker start HA bij elke boot.

### Vindbaar als `martha.local`: avahi-daemon
`avahi-daemon` staat in de bundle (naast `docker.io` en `docker-compose-v2`) en wordt door
`install.sh` geïnstalleerd en aangezet, in beide routes. Daarmee is de pc via mDNS te vinden
als `<hostnaam>.local`, standaard `martha.local`, ook zonder DNS-server of internet.
`install.sh` zet `deny-interfaces=docker0` in `/etc/avahi/avahi-daemon.conf`, anders publiceert
avahi ook het onbereikbare adres van de Docker-bridge (172.17.0.1). Home Assistant draait met
host-networking een eigen mDNS-stack (zeroconf) naast avahi; beide delen poort 5353, zoals op HA OS.

### Van buitenaf: Tailscale
De gebruiker wil HA vanaf internet veilig gebruiken in de app op de iPhone (verzoek van de
gebruiker, 2026-11-14). Daarvoor staat Tailscale op martha, als pakket op de host, net als avahi;
geen container (C6). **Uitzondering op C1** (keuze van de gebruiker, 2026-11-14): `host/tailscale.sh`
haalt het pakket via internet uit de gesigneerde apt-bron van Tailscale (`pkgs.tailscale.com`,
suite van het OS, sleutel in `/usr/share/keyrings/tailscale-archive-keyring.gpg`), niet uit de
bundle; `install.sh` doet niets met Tailscale. Het script is idempotent, zet `tailscaled` aan en
logt in met `tailscale up` (een link die de gebruiker één keer opent met zijn Tailscale-account).
`--accept-dns=false`: martha houdt zijn eigen DNS, hij hoeft alleen bereikbaar te zijn.
Er gaat geen poort open in de router: alleen apparaten in het tailnet van de gebruiker bereiken
martha, versleuteld (WireGuard). Zonder internet draait HA lokaal gewoon door (C1a); alleen de
toegang van buitenaf valt dan weg. Het verlopen van de sleutel van martha staat uit in de
beheerconsole van Tailscale (anders na 180 dagen opnieuw inloggen). Kosten: geen (Personal-plan,
privégebruik).

### iCloud-foto's: icloudpd
`host/icloudpd.sh` downloadt foto's uit iCloud naar martha (verzoek van de gebruiker, 2026-12-28)
met [icloudpd](https://github.com/icloud-photos-downloader/icloud_photos_downloader) (MIT). Het is
een los programma dat de gebruiker zelf start, geen container (C6) en geen dienst; versie en
checksum staan vast in het script. **Uitzondering op C1**, net als Tailscale: het haalt het
programma en de foto's via internet; `install.sh` doet er niets mee. Het kopieert alleen: in
iCloud wordt niets verwijderd.
- **Meerdere accounts**: elk Apple-account heeft een eigen sessie en een eigen map
  (`~/photos/icloud/<Apple-account>/personal` en `/shared`; de sessies staan apart, in `~/icloudpd`). Zonder keuze downloadt het de persoonlijke
  bibliotheek; de gedeelde alleen met `shared`, en die is via één van de leden genoeg.
- **Inloggen** gaat via de webpagina van icloudpd op poort 8080, alleen op martha's
  Tailscale-adres: die pagina heeft zelf geen beveiliging. Het wachtwoord wordt niet bewaard, de
  sessie wel (ongeveer twee maanden geldig). Accountnamen, sessies en foto's staan nooit in de
  repo (publiek).
- **Getest op 2026-12-28** met icloudpd zelf: de 20 nieuwste van de persoonlijke en van de gedeelde
  bibliotheek van één account zonder Advanced Data Protection (ADP). Het script zelf is getest tot
  aan het inloggen. Met ADP is `--adp-web-access` nodig; dat is niet getest. Zonder ADP wacht die
  optie op een goedkeuring die nooit komt.

### Back-upstrategie voor de foto's
Keuze van de gebruiker, 2026-12-28. **Nog niet gebouwd**, behalve het downloaden met de hand
(`host/icloudpd.sh`, hierboven).

Bron: de iPhones van twee gebruikers, elk met een eigen Apple-account en samen een gedeelde
bibliotheek; 200 GB iCloud-opslag. Elke foto staat zo op drie plekken: iCloud, martha en Hetzner.
1. **Elke nacht, incrementeel, van iCloud naar martha**: alleen de nieuwe foto's, van de
   persoonlijke bibliotheek van beide accounts en, via één account, de gedeelde.
2. **Daarna van martha naar een Hetzner Storage Box**. Voorstel: BX11 (1 TB), versleuteld met
   restic over SFTP. Niet via de bestaande beheerde Nextcloud: die kan alleen WebDAV.

- **De nachtelijke back-up voegt alleen toe.** iCloud synchroniseert: een foto die daar verdwijnt,
  verdwijnt ook van de iPhones. Op martha en bij Hetzner blijft hij staan. Dus nooit icloudpd's
  `--auto-delete`, en het opruimen van oude restic-snapshots mag geen foto's kosten.
- **iCloud vol**: icloudpd kan oude foto's uit iCloud verwijderen nadat ze gedownload zijn, maar
  **nooit automatisch** (keuze van de gebruiker): een apart commando dat de gebruiker zelf start,
  dat eerst toont wat er weg zou gaan en pas na bevestiging verwijdert. Voorwaarde: terugzetten
  vanaf Hetzner is getest, want daarna zijn er van die foto's nog maar twee kopieën. Uit de
  gedeelde bibliotheek verdwijnen ze voor alle leden.
- **Opnieuw inloggen**: Apple beëindigt een sessie na ongeveer twee maanden. Dan krijgt de
  gebruiker van dat account een melding op de eigen iPhone (HA-app) met een link naar de
  inlogpagina, om het zelf te doen (verzoek van de gebruiker; via HA en niet via ntfy, Pushover of
  e-mail, keuze van de gebruiker, 2026-12-28). Elke gebruiker heeft daarvoor de
  HA-app en Tailscale nodig. Voorstel: de beheerder krijgt ook een melding als een back-up mislukt.
- **Het restic-wachtwoord staat ook buiten martha.** Zonder dat wachtwoord is de back-up bij Hetzner
  onbruikbaar. Wachtwoorden, sleutels en accountnamen staan nooit in de repo.
- **Bekijken** gebeurt op martha, met Immich (hieronder), niet op de Storage Box, die alleen
  opslag is.
- **Foto's van een losse camera** (SD-kaart) komen in `~/photos/camera`, naast `~/photos/icloud`,
  en gaan mee in dezelfde back-up. Hoe ze van de kaart op martha komen is nog niet besloten.

### Foto's bekijken: Immich
`host/immich.sh` start [Immich](https://immich.app) (AGPL) op martha, poort 2283 (verzoek van de
gebruiker, 2026-12-29). Het toont iCloud- en camerafoto's samen in één tijdlijn. Een eigen
compose-project (`host/immich/docker-compose.yml`, vier containers) in `~/immich`, los van Home
Assistant. **Uitzondering op C1**, net als Tailscale: de images komen via internet, de versie staat
vast in het script; `install.sh` en de deploy doen er niets mee.
- **Alleen-lezen**: Immich krijgt `~/photos` read-only, als twee externe bibliotheken (`iCloud` en
  `Camera`) van de eerste gebruiker. Het kan foto's daar dus niet wijzigen of wissen. De
  iCloud-sessies (`~/icloudpd`) ziet het niet. Nieuwe foto's vindt het elke nacht, of meteen door
  het script opnieuw te draaien (zolang het eerste wachtwoord nog geldt) of via *Scan* in Immich.
- **Toegang**: via het LAN en Tailscale, met een Immich-account. De poort staat niet open naar
  internet. Het verkeer is http; alleen via Tailscale is het versleuteld.
- **In de iPhone-app staan back-up en *Free up space* uit.** De back-up zou dezelfde foto's nog eens
  uploaden, en *Free up space* verwijdert ze van de iPhone en daarmee ook uit iCloud.
- **Getest op 2026-12-29** met 43 testbestanden uit iCloud en één gegenereerde testfoto met de
  EXIF-gegevens van een spiegelreflexcamera. RAW-bestanden zijn niet getest.

### Landschap als C4-diagram
Welke applicaties er zijn en hoe de belangrijkste datastromen lopen, staat als **C4** in tekst in
[docs/architectuur/](docs/architectuur/) (keuze van de gebruiker, 2026-12-29: een open, overdraagbaar
formaat in de repo, als basis om over opslag en back-up van de foto's te brainstormen).
- [1-landschap](docs/architectuur/1-landschap.svg): System Landscape, alle systemen van nu.
- [2-containers-huisautomatisering](docs/architectuur/2-containers-huisautomatisering.svg): Container,
  Home Assistant en wat erbij hoort, van nu.
- [3-containers-fotoarchief](docs/architectuur/3-containers-fotoarchief.svg): Container, de foto's;
  gestippeld is gepland en nog niet gebouwd (zie *Back-upstrategie voor de foto's*).
- **De conventies van C4 zelf** (verzoek van de gebruiker, 2026-12-29;
  [notatie](https://c4model.com/diagrams/notation), [checklist](https://c4model.com/diagrams/checklist)):
  één niveau per diagram; een titel met soort en bereik; een legenda; elk element met type,
  omschrijving en (bij containers) technologie; elke lijn één richting, met een label dat bij die
  richting past en tussen containers het protocol; afkortingen uitgelegd. *Container* is in C4 een
  applicatie of opslag, geen Docker-container; waar iets draait hoort in een deployment-diagram.
- **PlantUML met C4-PlantUML**, niet Structurizr DSL (keuze van Claude): een enkel jar-bestand (MIT)
  bevat de C4-bibliotheek en de layout (Smetana), dus Java is genoeg, zonder Graphviz of server.
- `bash docs/architectuur/render.sh` maakt van elke `.puml` een SVG. De eerste keer haalt het het
  jar-bestand op (versie en checksum staan vast); daarna werkt het offline. De SVG's staan ook in
  de repo. Dit is gereedschap voor de documentatie; op martha hoeft het niet te staan (C1).
- Verandert het landschap, pas dan het diagram in dezelfde commit aan.

### Route A: autoinstall
`autoinstall.yaml` staat in de root van de USB-stick (Ubuntu 24.04+ leest die vanzelf).
Omdat `autoinstall` niet op de kernel-commandline staat, **vraagt de installer om
bevestiging** voordat er een schijf gewist wordt: een vangnet tegen een stick die per
ongeluk in de verkeerde pc zit. Verder:
- LVM over de hele grootste schijf (`sizing-policy: all`).
- DHCP op elke `e*`-netwerkkaart, `optional: true`, zodat booten zonder netwerk niet blijft wachten.
  Subiquity schrijft deze `match`-config letterlijk naar de netplan van het doelsysteem, dus ook
  een kabel die pas later wordt ingestoken krijgt via DHCP een adres.
- `apt.fallback: offline-install`, en geen geoip, codecs, drivers of installer-refresh.
- OpenSSH-server (zit in de ISO-pool). Met een SSH-key geldt key-only login, anders een wachtwoord.
- Wachtwoord als SHA-512 crypt-hash (`openssl` uit Git for Windows). Het wachtwoord zelf komt niet op de stick.
- `late-commands` kopiëren de bundle naar `/opt/martha` en zetten `martha-firstboot.service` aan.
- `shutdown: poweroff`, zodat je de stick eruit haalt voordat de pc opnieuw opstart.

Docker kan niet tijdens de installatie (in de chroot) geïnstalleerd en gestart worden.
Daarom gebeurt dat bij de eerste boot. De service draait eenmalig (marker in
`/var/lib/martha/installed`) en toont de voortgang op de console.

### Route B: bestaande lege server
Dezelfde `install.sh`, op twee manieren bij de server gebracht. Vereisten: Ubuntu Server
26.04 amd64 met de standaard `ubuntu-archive-keyring`.
- **Via SSH** (`2. ssh/install-ssh.ps1`): de ingebouwde OpenSSH-client van Windows (geen
  extra tools, alleen LAN, geen internet). Het script controleert eerst release en
  architectuur, kopieert daarna met `scp` naar `~/martha-bundle` (in de home, niet in
  `/tmp`, dat een tmpfs in RAM kan zijn) en draait `install.sh` met `ssh -t`, zodat
  sudo om een wachtwoord kan vragen. Daarna ruimt het de bundle op, want het image zit dan al in Docker.
  Remote commando's bevatten geen dubbele quotes: Windows PowerShell 5.1 verminkt die bij het aanroepen van native programma's.
- **Via USB** (`make-usb.ps1 -BundleOnly`), daarna handmatig mounten en `install.sh` starten.

### Bekabeld netwerk achteraf
Internet of LAN kan later bijkomen. Daarom moet elke bekabelde poort DHCP doen, ook als er
tijdens de installatie geen kabel in zat. Route A regelt dat via de `network`-sectie van de
autoinstall. Voor route B voegt `install.sh` `/etc/netplan/90-martha-lan.yaml` toe (DHCP op
`e*`, `optional: true`), maar **alleen als `netplan get ethernets` leeg is**. Een bestaande
(bijvoorbeeld statische) configuratie blijft dus ongemoeid. Activeren gaat met `netplan generate`
plus `networkctl reload`, niet met `netplan apply`, zodat een SSH-sessie niet wegvalt.

### Updates
Een nieuwe bundle (`download.ps1`) plus `install.sh` op de doel-pc. Dat is idempotent:
`apt-get install` brengt Docker naar de bundleversie, het nieuwe image wordt geladen en
compose maakt de container opnieuw aan. **Niet** inbegrepen: offline security-updates
van het hele OS. Dat zou een volledigere mirror vragen en is een open punt.

### Opslag van meetdata (ADR-001)
Besluit en afwegingen: [docs/adr/ADR-001-opslag-energie-en-sensordata.md](docs/adr/ADR-001-opslag-energie-en-sensordata.md).
HA leest en stuurt alle apparaten via zijn integraties. Recorder en LTSS schrijven naar
één PostgreSQL-server met TimescaleDB.

- **Container `timescaledb`:** image `timescale/timescaledb:<versie>-pg18` (Alpine, met de
  Timescale-licentie voor compressie en continuous aggregates; de `-ha`-variant met PostGIS
  is onnodig groot). Database en gebruiker `homeassistant`. Alleen op `127.0.0.1:5432`;
  analyses vanaf een andere pc gaan via een SSH-tunnel
  (`ssh -L 5432:127.0.0.1:5432 david@martha.local`). Data in `/opt/homeassistant/postgres`
  (de ouder van `PGDATA`, zoals PostgreSQL 18 aanraadt), op de SSD van martha.
  Telemetrie staat uit, `timescaledb-tune` krijgt 1 GB RAM.
  **`max_connections = 100`** (als `-c` in `docker-compose.yml`, dus ook voor een bestaande
  database). `timescaledb-tune` zet bij 1 GB 25, en HA alleen houdt er al zoveel open
  (Recorder, LTSS en de pool van de SQL-sensoren). Daarna weigerde PostgreSQL elke nieuwe
  verbinding, ook `psql`, `pg_dump` (back-ups) en de setup-scripts (gevonden op martha,
  2026-10-19, met 25 open verbindingen van HA).
- **Wachtwoord:** één keer gegenereerd door `install.sh`, in `/opt/homeassistant/db.env`
  (0600, voor de container) en als `martha_db_url` in `secrets.yaml` (voor HA).
- **HA-config:** `packages/martha_storage.yaml` (Recorder en LTSS). `install.sh` zet hem
  alleen neer als hij ontbreekt, zodat eigen wijzigingen (de include-lijst) blijven staan.
  `configuration.yaml` krijgt `homeassistant: packages: !include_dir_named packages`. Bij een
  verse installatie schrijft `install.sh` HA's standaard-`configuration.yaml` zelf, zodat HA
  vanaf de eerste start PostgreSQL gebruikt.
- **LTSS** (v2.1.1) staat in de bundle, niet via HACS (C1). Zijn requirements `psycopg2-binary`
  en `geoalchemy2` zitten niet in het HA-image (dat heeft wel `psycopg2` en `sqlalchemy`) en
  komen als wheels mee (C21). `download.ps1` haalt van `psycopg2-binary` de musllinux-wheels
  voor alle CPython-versies; `uv` kiest de wheel die past bij de Python van het image. Die map
  wordt bij elke `install.sh` opnieuw opgebouwd, dus een HA-update met een nieuwere Python werkt
  zolang de wheel voor die versie in de bundle zit. *Gevolg:* via `PYTHONPATH` overschaduwt
  `psycopg2-binary` de `psycopg2` uit het image, ook voor de Recorder. Het is dezelfde
  bibliotheek, met een eigen libpq.
- **Schema** (`host/db/timescale.sql`, idempotent, bij elke `install.sh`):
  - `ltss`: hypertable met chunks van een dag, zelf aangemaakt met precies de kolommen en
    indexnamen van LTSS, zodat de aggregates al bestaan voordat LTSS verbindt. Compressie na
    7 dagen, retentie 30 dagen. Een trigger haalt alleen-UI-attributen weg (`icon`,
    `entity_picture`, `options` enz.), omdat LTSS geen `ignore_attributes` kent.
  - `ltss_1m` (onbeperkt sinds 2026-10-08, keuze van de gebruiker; compressie na 30 dagen;
    een oude retentie van 2 jaar haalt het script weg) en `ltss_1h` (onbeperkt, gebouwd op
    `ltss_1m`): alleen numerieke states, met `value_avg`, `value_min`, `value_max`,
    `value_last`, `samples`, `state_class` en `unit`. Tellers gebruiken `value_last`,
    momentane waarden `value_avg`. Het gemiddelde is per sample, niet tijdgewogen.
  - Policies gebruiken `if_not_exists`: een ander interval in het script verandert een
    bestaande policy niet. Een andere aggregate-query vraagt drop en opnieuw aanmaken.
- **Granulariteit:** throttlen gebeurt bij de bron (opties van de integratie, zoals het
  DSMR-update-interval). Filteren gebeurt met de include/exclude-lijst van LTSS. De Recorder
  blijft ongefilterd, want het energiedashboard heeft zijn statistieken nodig.
- **Gaten:** HA schrijft alleen bij een wijziging, dus vul gaten met de vorige waarde:

  ```sql
  SELECT time_bucket_gapfill('1 minute', bucket) AS t,
         locf(last(value_avg, bucket)) AS watt
  FROM ltss_1m
  WHERE entity_id = 'sensor.power_consumption'
    AND bucket > now() - INTERVAL '1 day' AND bucket < now()
  GROUP BY t ORDER BY t;
  ```

### P1-meter (DSMR)
De slimme meter is een Landis+Gyr E360 (DSMR 5.0, `/XMX5LGF…`). Hij stuurt elke seconde een
telegram via een FTDI-P1-kabel (`/dev/ttyUSB0`). HA leest hem met de ingebouwde DSMR-integratie.
Die wordt neergezet door `host/ha/setup_p1.py` (handmatig, als root, na `martha-ha token`), via de
config-flow-API en de websocket met het root-token:
- **Update-interval van 10 s.** De meter stuurt elke seconde, maar elke seconde is te veel voor
  Recorder en LTSS. Met 10 s heeft `ltss_1m` tot 6 samples per minuut voor gemiddelde, minimum
  en maximum.
- **Alle sensoren aan**, ook die HA standaard uitzet: spanning, stroom en vermogen per fase,
  stroomuitvallen, spanningsdips en -pieken, en het tijdstip. Samen 17 sensoren.
- **Herstart in plaats van reload.** Een optiewijziging en het aanzetten van entities plannen
  allebei een reload van de integratie. Overlappende DSMR-reloads laten de oude entities staan
  ("unique ID … already exists"), en die sensoren werken dan niet meer bij (gevonden op martha,
  2026-10-08). Het script herstart HA daarom één keer, en alleen als er iets veranderde.
- **Opslag** via LTSS (domein `sensor`). Per minuut staan ze voor altijd in `ltss_1m` (zie
  *Opslag van meetdata*). Alleen numerieke states komen in de aggregates. Het actieve tarief
  (`normal`/`low`) en het tijdstip zijn tekst, dus die staan alleen 30 dagen ruw in `ltss`.
- **Niet beschikbaar in HA**: het tekstbericht (`0-0:96.13.0`), het storingslogboek
  (`1-0:99.97.0`) en het tijdstip van de gasmeting. De equipment-ID's zijn de serienummers
  van de devices. Teruglevering in kWh is `unknown` zolang de teller op 0 staat (DSMR-gedrag).
- **Poort:** het vaste pad `/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_…-if00-port0`
  (sinds 2026-12-04; daarvoor `/dev/ttyUSB0`). Met de Zigbee-stick erbij kan de
  `ttyUSB`-nummering per boot wisselen; de container heeft daarom `/dev/serial` van de host
  (zie *Home Assistant-container*). Zonder `--port` kiest het script de enige adapter in
  `by-id` die geen Zigbee-stick is (`setup_zigbee.ZIGBEE`). DSMR heeft geen stap om de poort te
  wijzigen; staat een bestaande entry op een `ttyUSB`-pad, dan zet het script die om naar het
  `by-id`-pad door `.storage/core.config_entries` aan te passen terwijl HA gestopt is.
- **Dashboard** (C25: pagina *Gebruik woning* op Elektriciteit, pagina *Gas* op Verwarming; storage-modus, in `.storage/lovelace.*`):
  history-graphs (24 uur, uit de Recorder) en statistics-graphs (uur tot en met jaar, uit de
  long-term statistics). Spanning, stroom, fasen en storingen staan niet meer op een pagina. Het minuutdetail van langer dan 10 dagen geleden staat alleen in
  TimescaleDB; HA zelf toont dat niet.
- **Gasverbruik:** een staafgrafiek met een datumkiezer (standaard vandaag sinds 2026-11-17, eerst deze week).
  Sinds 2026-11-17 is elke staaf gesplitst: onderaan *Verwarming* (rood, `martha:gas_space`),
  daarboven *Tapwater* (cyaan, `martha:gas_dhw`), per heel uur door `boiler.py` geschreven, dus
  zonder het lopende uur (verzoek van de gebruiker). Eerder één staaf uit HA's statistieken van
  de gasmeter (zie *Datumkiezers* bij Zonnepanelen; 2026-11-11), daarvoor een lijngrafiek per 5
  minuten over 24 uur.
- **Gas verdeeld is weg** (verzoek van de gebruiker, 2026-11-17): de kaart en de pagina
  `gas-verdeeld` staan niet meer op de pagina Gas. De sensoren `heat_gas_recent` en
  `heat_gas_split` en `martha-gas-split.js` blijven bestaan. Wat volgt beschreef de kaart:
- **Gas verdeeld (afgelopen uur)**, als tweede op de pagina *Gas* (verzoek van de gebruiker,
  2026-10-30; onder *Gasverbruik* sinds 2026-11-11): het gas per melding van de gasmeter als traplijn in m³/h, zoals het gas in de
  thermostaatgrafiek. Het vlak onder de lijn heeft de kleur van wat de tapwaterherkenning
  (`heat_gas`) koos: donkergroen voor verwarming, lichtgroen voor tapwater (C27) (ook *los*), zodat je ziet wat
  de herkenning kiest. Eigen kaart
  `host/ha/www/martha-gas-split.js`; de reeks komt uit `heat_1m` via `heat_gas_recent()` als
  attribuut `reeks` van de SQL-sensor `heat_gas_recent`. Een tik op de grafiek opent de subview
  *Gas verdeeld* (`gas-verdeeld`) met de grafiek groot en, net als HA's
  grafieken, interactief: zoomen met scrollen of twee vingers, slepen door de tijd, de waarden
  bij aanwijzen of tikken, knoppen voor in- en uitzoomen en *Nu*. Oudere stukken komen uit de
  geschiedenis in de recorder van de template-sensor `heat_gas_split`, een kopie van de reeks
  (de recorder slaat de attributen van een SQL-sensor niet op). Elke toestand bevat het laatste
  uur; de nieuwste per interval telt, dus terug tot `purge_keep_days` (10 dagen), en niet verder dan
  2026-10-30, toen de sensor er kwam.

### Zonnepanelen
Eisen, beslissingen (Z1–Z10) en ontwerp: [docs/zonnepanelen.md](docs/zonnepanelen.md). In het
kort: een Growatt MIN 3000TL-XH met een ShineLink op de LAN, sinds 2026-11-11 lokaal gelezen door
de ingebouwde **Modbus-integratie** van HA (Modbus TCP op de stick, poort 502, vast IP; keuze van
de gebruiker, zie Z6). De stick stuurt daarnaast gewoon naar de Growatt-cloud. Eerder gepland:
**Grott als systemd-service**
op martha. Dat is geen container, dus C6 blijft gelden; de broncode gaat mee in de bundle (C1),
maar staat niet in git (C23). Grott stuurt naar een webhook van HA. Zonder internet stuurt
`martha_grott.py` de datalogger door naar een lokale grottserver (alleen op localhost), omdat
Grott in proxy-modus anders niets verwerkt (C1a). Alle berekeningen zitten in TimescaleDB
(`host/db/solar.sql`, tabel `solar_1m` per minuut) en worden in HA getoond via SQL-sensoren en
HA-statistieken. Tarieven en investering zijn helpers in HA, en LTSS bewaart hun historie.
Martha heeft een vast IP-adres nodig (DHCP-reservering), omdat de stick geen `.local` kent.
- **Pagina's op Elektriciteit** (verzoek van de gebruiker, 2026-11-11): alleen *Gebruik woning*,
  *Zonnepanelen*, *Batterij* (sinds 2026-11-13) en *Instellingen*. *Omvormer*, *Investering*, *Overschot* en *Contract* staan er
  niet meer op, en bij *Instellingen* ook niet de helpers van het dynamische contract. De
  sensoren, helpers en berekeningen erachter blijven bestaan. De **terugleverkosten** (per kWh
  en per maand) zijn wel weg, ook als helper (verzoek van de gebruiker, 2026-11-14: niet in
  gebruik); de berekeningen rekenen ze als 0 (`coalesce`). Op het overzicht staan
  de knoppen *Levering* (links), *Gebruik woning* (midden) en *Instellingen* (verzoek van de
  gebruiker, 2026-11-16; Levering eerst via een sortering in `dashboards.collect()`).
- **Totalen naast de titel in plaats van tabellen** (verzoek van de gebruiker, 2026-11-17): de
  tabellen *Nu*, *Dag*, *Week*, *Maand* staan nergens meer (overzichten van Verwarming en
  Tapwater, Zonnepanelen, Levering; wat elders in dit document over die tabellen staat, geldt
  niet meer). De totalen van de gekozen dagen staan rechts naast de titel van de eerste grafiek
  (`picked(summary=...)`): *Opwek* op Zonnepanelen: *Naar huis* (kWh, besparing
  `martha:pv_saving`) en *Naar net* (kWh, vergoeding `martha:pv_revenue`, `revenue_export`, in
  2026 gesaldeerd) en *Totaal*; *Gasverbruik* op Gas: *Verwarming* en *Tapwater* in m³ en €
  (`martha:gas_space`, `gas_dhw`, `gas_space_cost`, `gas_dhw_cost` uit `heat_1m`, door
  `boiler.py` per heel uur geschreven) en *Totaal*; *Tapwater per uur* op Tapwater: *Tapwater* in
  L en *Gas* in m³ en € (geen totaal: andere eenheden). Bij een totaalregel moeten alle regels
  dezelfde eenheid hebben; *Totaal* staat bovenaan, en de schakelaar *5 min | uur* staat op
  dezelfde regel tussen de titel en de totalen, zodat hij geen extra hoogte kost (verzoek van de
  gebruiker, 2026-11-17). *Gasverbruik* begint sindsdien op vandaag (eerst deze week).
- **Totalen naast de titel van *Levering*** (verzoek van de gebruiker, 2026-11-17; in plaats van
  de tabel, die daarom van Levering weg is): rechts naast de titel per regel *Net*, *PV* en
  *Totaal*, elk in kWh en €, over de dagen van de datumkiezer (hele uren, zoals de grafiek).
  Net € = `martha:grid_cost`, PV € = `martha:pv_saving` (wat die stroom uit het net had gekost,
  `saving_self` uit `solar_1m`), beide per heel uur door `battery.py` geschreven; kWh uit
  `solar_total_import` en `solar_total_self_use`. `martha-period-graph.js` met `summary` tekent
  dan zelf de kop (titel en schakelaar links, totalen rechts) en zet HA's grafiek zonder titel,
  rand en achtergrond eronder.
  **Besparing is geen kosten** (verzoek van de gebruiker, 2026-11-17): bij *PV* (op *Levering* en
  *Levering met batterij*) staat het bedrag als *bespaard* en telt het **niet** mee in de euro's
  van *Totaal*; bij *Batterij* ook *bespaard*: wat de ontladen kWh uit het net hadden gekost
  (`martha:battery_discharge_value`, kolom `discharged_value`; verzoek van de gebruiker,
  2026-11-17, in plaats van de afschrijving, die `martha:battery_wear` nog wel schrijft maar
  nergens toont); *Totaal* € is daar dus wat je aan het net betaalt. Op *Opwek* staan *bespaard* (naar huis) en *vergoeding* (naar net), en telt
  *Totaal* beide op. In `summary` per regel `cost_label` (het woord voor het bedrag) en
  `in_total: false`. Echte kosten van de PV-stroom (afschrijving van de panelen per kWh) staan
  er niet: daarvoor ontbreekt de verwachte opwek per jaar.
  Sindsdien staat een besparing overal als **een min voor het bedrag** in plaats van het woord
  *bespaard* (verzoek van de gebruiker, 2026-11-17), bv. `PV 1,11 kWh · -0,30 €`
  (`cost_label: "-"`); ook op *Opwek* bij *Naar huis* en *Naar net* (de vergoeding), en daar
  dus ook bij *Totaal*: krijgen alle regels die meetellen een min, dan *Totaal* ook (verzoek van
  de gebruiker, 2026-11-17).
  Tussen kWh en euro's staat geen punt meer, alleen wat ruimte (verzoek van de gebruiker,
  2026-11-17); de totalen staan in drie kolommen (naam, hoeveelheid, euro's), de bedragen rechts
  uitgelijnd, zodat ze onder elkaar staan (verzoek van de gebruiker, 2026-11-17).
- **De pagina Levering** (`/levering`, verzoek van de gebruiker, 2026-11-16; icoon de bliksem van Elektriciteit, `mdi:flash`, 2026-11-17) toont alleen de
  grafiek *Levering* (het gebruik uit het net en uit pv, met een datumkiezer; eerst *Gebruik
  woning* genoemd, verzoek van de gebruiker, 2026-11-16), daaronder
  de tabel die eerst op het overzicht van Elektriciteit stond (`now_table()`; verzoek van de
  gebruiker, 2026-11-16; het overzicht heeft sindsdien alleen de stroomkaart en de knoppen) en dan een knop **Zonnepanelen** naar de pagina met alle pv-informatie hieronder, met
  daarnaast de knop **Batterij** (verzoek van de gebruiker, 2026-11-16; eerst op het overzicht).
  Links daarvan de knop **Net** (verzoek van de gebruiker, 2026-11-17) naar de pagina *Net*
  (`/net`, `setup_p1.views()`): onder één datumkiezer (standaard vandaag, collectie `grid`)
  *Uit het net* (één grijze reeks, `solar_total_import`, zonder onderscheid dal en normaal;
  zonder de pv-berekeningen beide tarieven, allebei grijs; verzoek van de gebruiker,
  2026-11-17), *Kosten* (wat dat kostte in €, ook grijs (verzoek van de gebruiker, 2026-11-17;
  eerst zalm): `martha:grid_cost`, per heel uur `cost_import` uit `solar_1m`, door `battery.py`
  bij elk nieuw uur geschreven) en *Vermogen* (de grafiek *Naar het net* is weg; verzoek van de
  gebruiker, 2026-11-17) (uit en naar het net, per 5 minuten), dan de kaart *Meter* (tarief nu, de vier
  meterstanden, spanning en stroom per fase, laatste meting) en het contract.
  Een pagina *Instellingen* is er niet meer (verzoek van de gebruiker, 2026-11-17): de
  instellingen van het net (*Contract*: de tarieven en de terugleververgoeding) staan onderaan
  Net (eerst onderaan Levering), die van de panelen (*Start* en *Investering*) onderaan Zonnepanelen; de batterij
  heeft haar eigen pagina *Instellingen batterij*.
  Die pagina's hebben geen knop op het overzicht en hun terugpijl gaat naar Levering (`parent` in de view,
  `dashboards.write()`). De knoppen staan direct onder de grafiek, de tabel daaronder (verzoek
  van de gebruiker, 2026-11-17; eerst de tabel boven de knoppen).
- **Overzichten van Verwarming en Tapwater net zo** (verzoek van de gebruiker, 2026-11-17): eerst
  de eerste grafiek (Verwarming: de thermostaatgrafiek; Tapwater: de datumkiezer met *Tapwater
  per uur*), dan de knoppen, dan de rest (de tabel, op Verwarming de thermostaatkaart, en op
  Tapwater daarna *Gas voor tapwater per uur*). `overview()` in `dashboards.py`; wat elders staat over de tabel bovenaan en de
  knoppen onderaan geldt niet meer.
- **De pagina Zonnepanelen** (verzoek van de gebruiker, 2026-11-11; sinds 2026-11-16 onder Levering) toont alleen drie dingen, onder
  een titel zonder ondertitel,
  en wijkt dus af van de vaste indeling (C25):
  1. de tabel *Nu*, *Dag*, *Week*, *Maand* zoals op de overzichten (`now_table()`): `kWh` =
     opwek = *naar net* + *naar huis*, zodat de verdeling optelt tot 100% (vóór de koppeling van de
     omvormer was alleen de teruglevering bekend) (*Nu* in kW), *Besparing €* = kWh naar het huis × de kWh-prijs (inkoop) van die
     minuut (verzoek van de gebruiker, 2026-11-11; `saving_self` in `solar_1d`; *Nu* in €/u
     met de prijs van nu). Een eerdere versie rekende met de teruglevering (`saving_export`, de
     kolom blijft). Uit `solar_home()`: *Nu* uit het laatste vermogen van de omvormer en de
     teruglevering van de P1-meter (rol `export_power`), de periodes uit `solar_1d`. Linksboven
     hoe lang de laatste meting van de omvormer geleden is. Onder *Opwek kWh* staat de verdeling: *naar net* (teruglevering) en *naar huis* (eigen gebruik), met *Nu* in kW (verzoek van de gebruiker, 2026-11-11; extra rijen via `split` van `now_table()`). Direct onder *naar net* staat *vergoeding €* (wat de teruglevering opleverde: `revenue_export` uit `solar_1d`, *Nu* = teruglevering nu × de terugleververgoeding van nu, in €/u; via `under` van `now_table()`, sensoren `solar_home_revenue_*`) en onder *Besparing €* *Totaal €* (besparing + vergoeding, via `after`) (verzoek van de gebruiker, 2026-11-14; de vergoeding stond eerst als *Teruglevering €* onder de besparing);
  2. twee grafieken onder **één datumkiezer** (verzoek van de gebruiker, 2026-11-16; eerst elk een
     eigen; `dashboards.picked()` met `picker=False` voor de tweede, zie *Datumkiezers*
     hieronder). *Opwek* (standaard vandaag; verzoek van de gebruiker, 2026-11-13): een gestapelde balk met onderaan wat naar het huis ging
     (`solar_total_self_use`, limoen) en daarop wat naar het net (`solar_total_export`, teal;
     volgorde op verzoek van de gebruiker, 2026-11-13), bij een dag **een schakelaar *5 min | uur*,
     standaard per uur** (verzoek van de gebruiker, 2026-11-14; eerst standaard per 5 minuten; per 5 minuten
     ingezoomd op de laatste twee uur, tot nu of tot het eind van een eerdere dag, uitzoomen zoals
     in HA's grafieken; eigen kaart
     `host/ha/www/martha-period-graph.js` rond HA's grafiek, want die heeft geen schakelaar en een
     vaste `period` geldt ook voor week en maand; de kaart overschrijft HA's interne getter
     `_period`, dus na een frontend-update controleren; de keuze wordt niet onthouden; de
     5-minutenstatistieken bewaart HA `purge_keep_days` lang, oudere dagen alleen per uur),
     per dag bij een week of maand, per maand bij een jaar, uit HA's statistieken. HA houdt
     statistieken pas bij vanaf het moment dat een sensor bestaat; daardoor ontbrak de
     teruglevering van de dag waarop die sensor erbij kwam (2026-11-11).
     `setup_solar.backfill_statistics()` schrijft daarom bij elke run elk afgelopen uur van deze
     tellers opnieuw, met de som uit `solar_1m` (`recorder/import_statistics`). Bij uren die HA
     al had, blijft HA's eigen `state` staan, zodat HA daarna verder telt. HA telt de
     5-minutensommen door vanaf zijn eigen laatste som en neemt het lopende uur daaruit; daardoor
     stond er in *Gebruik* op Gebruik woning -127 kWh in het lopende uur (2026-11-13).
     `align_short_term()` verschuift daarom na elke backfill de 5-minutensommen met het verschil
     met de uursom van het laatste uur. *Vermogen*
     (standaard vandaag): het vermogen van de omvormer, uit de 5-minutenstatistieken (zo lang
     bewaard als de recorder zijn states bewaart; **altijd per 5 minuten**, ook als de datumkiezer
     anders zou kiezen: `period: 5minute` gaat in HA 2026.9 vóór de periode van de kiezer, verzoek
     van de gebruiker, 2026-11-13), met daarbij het bruto gebruik van het huis
     als blauwe lijn (verzoek van de gebruiker, 2026-11-13): de SQL-sensor
     `heat_home_elec_power`, hetzelfde als *Stroomverbruik nu* (`elec_now` van `heat_home()`)
     maar in W en met statistieken, zodat beide lijnen één as delen. De lijn begint op
     2026-11-13; eerder gebruik staat niet in HA's statistieken. Op de pagina Levering staat
     *Gebruik woning* (standaard vandaag, met dezelfde schakelaar *5 min | uur*; verzoek van de
     gebruiker, 2026-11-16, eerst op de pagina Gebruik woning): het gebruik van het huis
     gestapeld als *PV* (`solar_total_self_use`, limoen, onderaan) en *Net* (`solar_total_import`,
     beide tarieven samen, grijs).
  3. onderaan een kort overzicht *Sinds 11-11-2026* (verzoek van de gebruiker, 2026-11-11):
     opwek (*naar net* + *naar huis*), teruggeleverd aan het net (`solar_total_export`),
     gebruikt in het huis (`solar_total_self_use`) en de besparing (naar huis × de kWh-prijs van
     die minuut, `solar_total_saving_self`); direct onder *Teruggeleverd aan het net* staat *Vergoeding* (`solar_total_revenue_export`) en onderaan *Totaal verdiend* (besparing + vergoeding) (verzoek van de gebruiker, 2026-11-14; de vergoeding stond eerst als *Verdiend door teruglevering* onder de besparing). Vóór 2026-11-11 is er niets teruggeleverd, dus de
     totalen sinds de startdatum zijn de totalen sinds die dag.
     **Salderen in 2026** (verzoek van de gebruiker, 2026-11-16): tot 1-1-2027
     (`solar_netting_end()`) krijgt een teruggeleverde kWh de volle prijs van een kWh uit het net
     terug, per tarief (`export_low` × dal + `export_normal` × normaal); daarna de
     terugleververgoeding (`feed_in`). Dat geldt voor `revenue_export` in `solar_1m` (dus ook
     *vergoeding* in de tabel *Nu*/*Dag*/*Week*/*Maand*, *Totaal verdiend* en *Terugverdiend*),
     voor *vergoeding* *Nu* in `solar_home()`, en bij de vergelijking met een dynamisch contract
     (`dyn_revenue_export`: de volle dynamische inkoopprijs). Salderen gaat per jaar, maar de
     teruglevering van 11-11 t/m 31-12-2026 blijft ver onder het gebruik, dus alles wordt
     gesaldeerd. De batterij en de warmtepomp waarderen teruglevering nog tegen de
     terugleververgoeding (`price_export_net`). Onder *Sinds 11-11-2026* dezelfde rijen per
     periode (`solar_period()`, sensoren `solar_period_feed_in` en `solar_period_netting` met de
     waarden als attributen): eerst *Vanaf 1-1-2027 (terugleververgoeding)*, dan *11-11 t/m
     31-12-2026 (salderen)*, met *Gesaldeerd (volle prijs)* in plaats van *Vergoeding*.
  4. daaronder de tabel *Investering* (verzoek van de gebruiker, 2026-11-14; `solar_investment()`, sensor `solar_investment` met de waarden als attributen): kosten zonnepanelen (`investment` + `extra_costs`, 4100 €), teruggekregen (`refund`, subsidie en btw: 750 + 375 €), de **netto investering** (`solar_invested()`, ook gebruikt door de prognose en *terugverdiend*), terugverdiend (besparing + vergoeding sinds de start, `benefit` van `solar_totals()`), nog terug te verdienen, en de rente die aflossen van de hypotheek met de netto investering had bespaard: netto investering × hypotheekrente × (1 − aftrek) × dagen sinds de eerste dag dat de panelen leverden (11-11-2026: de gebruiker heeft de panelen sinds die dag; `solar_start()` is 23-10-2026 en telt hier niet, 2026-11-14) / 365,25, enkelvoudig. De hypotheekrente (`mortgage_rate`, 3,88%) is **bruto** (antwoord van de gebruiker, 2026-11-14); de aftrek (`mortgage_deduction`) staat standaard op 37,56%, het tarief van 2026. Onderaan *Panelen min aflossen* = terugverdiend − die rente. De helpers staan op *Instellingen* onder *Investering*.
- **Prognose** (verzoek van de gebruiker, 2026-11-19): wat de batterij over haar hele
  levensduur oplevert. Een knop *Prognose* op Thuis onder de stroomkaart, na *Levering* en
  *Gebruik woning* (pagina `/prognose`, terug naar Thuis). `battery.py` (`forecast()`) rekent
  het bij elke herberekening (nieuw uur, *Opslaan en herberekenen*) en zet het als markdown in
  `solar_result` (`battery_forecast`); de SQL-sensor `solar_battery_forecast` heeft de netto
  uitkomst als toestand en de tabellen als attribuut `detail`, dat de pagina toont.
  - **Modeljaar per uur** (`host/ha/battery_profile.csv`, in de repo: offline, C1): het
    gebruik uit het standaardprofiel **E1A_AZI_A** (huishoudens zonder teruglevering) uit
    *Profielen elektriciteit 2026 v1.00* (MFFBAS, energiedatawijzer.nl; kwartieren per uur
    opgeteld) en de opwek van **1 kWp in De Bilt** uit PVGIS 5.3 (SARAH3, 2023, 35° zuid, 14%
    verlies; 2023 ligt dicht bij de mediaan van 2014–2023; een algemene plek, niet het adres).
    Beide als aandeel van het jaar, per uur in UTC.
  - **Schalen naar de meting:** jaargebruik = gemeten gebruik (`use_total`) sinds de start van de
    batterij / het aandeel van het profiel in dezelfde uren; jaaropwek net zo met `pv`.
  - **De batterij** per uur over dat jaar (twee keer, zodat de lading op 1 januari die van 31
    december is), met de opgeslagen instellingen, de inkoopprijs van nu (dal: werkdagen 23–7 en
    het weekend, op de kalender van 2026) en de terugleververgoeding (na het salderen).
  - **Factor** = wat de simulatie op de echte minuten sinds de start ontlaadde / wat het
    modeljaar in dezelfde uren ontlaadde: wat de batterij nu doet tegenover het profiel (het
    profiel is gemiddeld en per uur, dus vlakker dan echt). Die factor schaalt de ontladen kWh,
    de opbrengst en de cycli van het modeljaar.
  - **Levensduur:** jaren = de nieuwe instelling *levensduur* (`battery_lifetime`, standaard 15
    jaar, op Investering), of minder als de cycli (`battery_cycles`) eerder op zijn. Opbrengst
    per jaar = vermeden inkoop × (1 + `growth_import`)^jaar − gemiste vergoeding × (1 +
    `growth_feed_in`)^jaar; de laatste jaar naar rato. *Netto* = opbrengst − aanschafprijs.
    Geen verlies aan capaciteit, geen disconto.
  - De pagina toont *Gemeten versus het profiel* (gebruik, opwek, uit de batterij, de factor),
    *Een jaar* per maand (gebruik, opwek, uit de batterij, opbrengst) en *Levensduur* (cycli per
    jaar, jaren, opbrengst, aanschafprijs, netto). Op 2026-11-19 (8,7 dagen gemeten): factor
    1,26, ca. 156 € per jaar, 15 jaar, netto ca. 2150 €. In november is de opwek klein, dus de
    jaaropwek is nog ruw geschat.
- **Batterij in vier pagina's** (verzoek van de gebruiker, 2026-11-17; wat hieronder over de
  pagina Batterij staat, geldt verder, behalve waar de kaarten staan). *Batterij* (`/batterij`)
  toont alleen *Levering met batterij* met de totalen, daaronder drie knoppen en dan het beleid.
  Sinds 2026-11-20 (verzoek van de gebruiker) staan direct onder de grafiek de knoppen **FIFO**
  en **Shaving** (zie *Batterijstrategie*), daaronder de terugknop en daaronder de drie knoppen.
  De knoppen gaan naar drie pagina's met terugpijl naar Batterij:
  - **Lading** (`/batterij-lading`): *Opladen van de batterij* en *Lading*, op een eigen
    datumkiezer. Daaronder **Cycli** (verzoek van de gebruiker, 2026-11-17; eerst *Cycli per uur*), met boven *Lading* en *Cycli* nog een datumkiezer die met de bovenste meegaat (zelfde collectie; verzoek van de gebruiker, 2026-11-17): welk deel
    van een volle cyclus elk uur gebruikt, *Opladen* (roze) en *Ontladen* (paars) gestapeld, zodat
    de bovenkant het totaal is. Een volle cyclus is de capaciteit erin én eruit, dus elke kWh
    telt voor 1 / (2 × capaciteit): bij 2 kWh is 200 Wh laden 1/20 en 400 Wh ontladen 2/20. Het
    zijn de kWh in de batterij zelf, zoals bij de sensor *Batterij cycli* en de afschrijving:
    opladen na het laadverlies, ontladen vóór het ontlaadverlies (`battery.CYCLES`,
    `martha:battery_cycle_charge` en `_discharge`, eenheid *cycli*). Rechtsboven de totalen van de gekozen dagen: *Totaal*, *Opladen*, *Ontladen* in cycli (verzoek van de gebruiker, 2026-11-17).
    De y-as van *Lading* loopt altijd van 0 tot de capaciteit van de batterij, ook als die
    verandert (verzoek van de gebruiker, 2026-11-20). De bovenkant komt uit de helper
    *Batterij: capaciteit*, via `max_y_entity` van `martha-period-graph.js`: die geeft HA's
    kaart een nieuwe `max_y_axis` zodra de helper verandert, zonder deploy. Het is de helper, niet
    de opgeslagen waarde: tot *Opslaan en herberekenen* past de lijn dus bij de oude capaciteit.
  - **Investering** (`/batterij-investering`): de grafiek **Opbrengst**, altijd **per uur**, een
    gestapelde staaf (verzoek van de gebruiker, 2026-11-17; eerst *Kosten en opbrengst* met
    drie losse staven): onderaan *Kosten* = cycli × cyclusprijs (de cycli van *Cycli*,
    opladen en ontladen; cyclusprijs = aanschafprijs / aantal cycli; `martha:battery_wear`,
    magenta `#d500f9`; eerst zwart, onzichtbaar in het donkere thema, verzoek van de gebruiker, 2026-11-17), daarboven *Netto winst* = opbrengst − kosten (`martha:battery_result`,
    lichtgroen `#7cb342`). De bovenkant is de opbrengst: de netto besparing, wat de ontladen kWh
    uit het net hadden gekost min de gemiste terugleververgoeding (`martha:battery_net_saving`,
    nog geschreven maar niet getoond). Rechtsboven de totalen van de gekozen dagen: *Bruto winst* (de opbrengst; de regel *Totaal* met een andere naam, `total_name`), *Kosten* en *Netto winst* in € (verzoek van de gebruiker, 2026-11-17). Is de netto winst negatief, dan staat dat deel onder
    nul. De afschrijving valt sindsdien in de uren van opladen én ontladen, half om half per
    capaciteit; in totaal verandert er niets. Daaronder de
    tabel *Besparing sinds 11-11-2026* en de financiële instellingen (*aanschafprijs*, *aantal
    cycli*, `battery.MONEY`) met de knop *Opslaan en herberekenen*.
  - **Instellingen** (`/batterij-instellingen`): alleen de instellingen van de batterij zelf
    (capaciteit, vermogen, rendement opladen en ontladen) met dezelfde knop. Sinds 2026-11-20
    daaronder een kaart **Shaving** met de drie instellingen van die strategie
    (`battery.SHAVING`).
- **Batterijstrategie** (verzoek van de gebruiker, 2026-11-20): met de knoppen **FIFO** en
  **Shaving** op Batterij kies je hoe de gesimuleerde batterij ontlaadt; alle batterijgegevens
  (statistieken, *Besparing*, cycli, de sensor *Batterijbesparing per jaar*, de prognose) worden
  daarmee herberekend. Opladen is bij beide gelijk.
  - **FIFO** is het beleid van tot nu toe: ontladen zodra het huis stroom uit het net zou halen.
  - **Shaving** ontlaadt alleen het deel dat het huis **boven** *Shaving: ontladen boven*
    (`_battery_shaving_power`, W, standaard 500) uit het net zou halen; tot dat vermogen levert
    het net. Het vermogen is dat van de minuut, uit het net, dus na de eigen opwek. Gekozen is
    het deel erboven (gewone peak shaving), niet alles zodra de vraag erboven komt. Is de batterij
    na het opladen van een minuut minstens *Shaving: als FIFO vanaf lading*
    (`_battery_shaving_fifo_from`, %, standaard 90) vol, dan ontlaadt ze als FIFO tot ze op
    *Shaving: als FIFO tot lading* (`_battery_shaving_fifo_to`, %, standaard 50) staat; daarna weer
    Shaving. De standaardwaarden zijn een schatting, aan te passen.
  - De keuze is `input_select.solar_battery_strategy` (opties *FIFO*, *Shaving*; zonder
    `initial`, zodat HA na een herstart de keuze houdt). Een knop kiest de optie. battery.py ziet
    de wijziging (die zit in de sleutel van `key_now`), slaat haar meteen op als
    `battery_strategy` (0 of 1) in `solar_battery_saved` en rekent opnieuw. Dat gaat **zonder**
    *Opslaan en herberekenen*: de knop is het kiezen zelf. De drie Shaving-instellingen tellen,
    net als de andere, pas na *Opslaan en herberekenen*.
  - Elke knop staat er twee keer, met `visibility` op de keuze: de gekozen knop met een
    gevuld rondje (`mdi:radiobox-marked`) in de kleur van een actieve toestand, de andere met
    een leeg rondje.
  - In SQL rekenen `solar_battery_recompute()` en `solar_simulate_battery()` dezelfde regel per
    minuut. De **prognose** rekent het modeljaar per uur als FIFO, want een vermogensgrens per
    minuut kan een uurprofiel niet volgen. Omdat de factor gemeten ÷ profiel is, neemt hij het
    verschil van Shaving mee; de voetnoot van de prognose zegt dat.
- **Piekvermogen uit het net** (verzoek van de gebruiker, 2026-11-20: zien hoe Shaving het
  vermogen uit het net dempt). Op Batterij onder de drie knoppen, op de datumkiezer bovenaan:
  het vermogen uit het net **per minuut**, *Zonder batterij* (lentegroen, zoals gemeten) en
  *Met batterij* (grijs, zoals *Net* in *Levering met batterij*). Met Shaving blijft *Met
  batterij* rond de grens zolang de batterij lading heeft; met FIFO zakt het tot nul.
  - **Op de kleinste korrel** (verzoek van de gebruiker, dezelfde dag; eerst het hoogste
    minuutvermogen per uur als statistiek, dat middelde te veel). De simulatie rekent per
    minuut, dus dat is de kleinste korrel. HA bewaart statistieken op zijn fijnst per 5 minuten
    en importeert alleen hele uren. Daarom zijn de minuten geen statistiek:
    `solar_battery_recompute()` zet ze in de tabel `solar_battery_1m` (`grid_w`,
    `grid_after_w`, W = kWh van de minuut × 60000) en de eigen kaart
    `martha-power-graph.js` leest ze met HA's actie **`sql.query`** (HA 2026.9, met antwoord;
    zelfde database, gebruiker `homeassistant`).
  - Een dag toont elke minuut (1440 punten). Bij een langere periode is elk punt de **hoogste
    minuut** van 5 minuten (week), 30 minuten (maand) of 6 uur (jaar), zodat het onder ca. 2100
    punten blijft en de pieken blijven staan; naast de titel staat welke korrel.
  - De kaart tekent met HA's eigen `ha-chart-base` (zoomen, hover, legenda zoals de andere
    grafieken). Dat element en de plek van de collectie van de datumkiezer
    (`hass.connection._energy_martha_battery`) zijn intern in HA's frontend, net als bij
    `martha-period-graph.js`; zonder ze toont de kaart een melding.
  - De P1-meter telt in hele Wh, dus het minuutvermogen gaat in stappen van 60 W; pieken binnen
    een minuut zie je niet, en de meter zelf toont hogere pieken.
  - Na een andere strategie of instelling: herlaad de pagina, zoals bij de andere grafieken.
  - De tabel krijgt per jaar ca. 525.000 rijen; bij elke herberekening gaat ze leeg
    (`TRUNCATE`) en in één `INSERT` opnieuw vol.
  - Teruglevering staat er niet in: opladen is bij FIFO en Shaving gelijk.
- **De pagina Batterij** (de instellingen en de knop *Opslaan en herberekenen* staan sinds
  2026-11-17 op een eigen pagina *Instellingen batterij*, `/batterij-instellingen`, achter een
  knop *Instellingen* onder de grafieken, met terugpijl naar Batterij; verzoek van de gebruiker)
  (verzoek van de gebruiker, 2026-11-13): een thuisbatterij doorrekenen op
  de gemeten data. Bovenaan de grafieken, daaronder de instellingen en het beleid. De instellingen: de capaciteit (kWh) en het laad- en ontlaadvermogen (kW), de
  bestaande helpers `input_number.solar_battery_capacity` en `_power`, en het rendement
  **apart voor opladen en ontladen** (`_battery_charge_efficiency`, `_battery_discharge_efficiency`,
  standaard 95% elk; verzoek van de gebruiker, 2026-11-14, vervangt één rendement heen en terug
  van 90%; de oude helper `_battery_efficiency` telt niet meer mee). Opladen: dat deel van een
  kWh komt in de batterij; ontladen: dat deel van een kWh uit de batterij komt in het huis.
  Verder de **aanschafprijs** (`_battery_price`, standaard 2500 EUR, ca. 500 EUR per kWh) en het
  **aantal cycli** dat de batterij meegaat (`_battery_cycles`, standaard 6000, LFP) voor de
  afschrijving (verzoek van de gebruiker, 2026-11-17; schattingen, aan te passen). Een nieuwe
  instelling krijgt bij de eerste run de waarde van haar helper zonder de knop.
  Daaronder de knop **Opslaan en herberekenen** (`input_button.solar_battery_apply`; verzoek
  van de gebruiker, 2026-11-14): een gewijzigde instelling telt **pas na die knop**, zodat je
  meerdere instellingen kunt aanpassen zonder tussentijdse herberekening (keuze van de
  gebruiker). De knop kopieert de helpers naar `solar_battery_saved`; de simulatie en
  `solar_results()` rekenen alleen met die waarden (`solar_battery_setting()`).
  Daaronder kort het **beleid** (verzoek van de gebruiker, 2026-11-13): opladen bij een overschot
  van de opwek, ontladen als het huis anders uit het net gebruikt; niet laden uit of ontladen
  naar het net.
  De grafieken, op één datumkiezer (standaard vandaag; verzoek van de gebruiker, 2026-11-13):
  eerst *Levering met batterij* (verzoek van de gebruiker, 2026-11-17; was *Gebruik met
  batterij*, onder *Opwek met batterij*), zoals *Levering*, gestapeld *PV*, *Batterij ontladen*
  (paars) en *Net*, met naast de titel de totalen en kosten van de gekozen dagen (verzoek van
  de gebruiker, 2026-11-17), zoals bij *Levering*: *Totaal*, *Net* (wat met de batterij nog uit
  het net komt, tegen de inkoopprijs van de minuut: `import_after_value`), *PV* (wat het uit het
  net had gekost, `martha:pv_saving`) en *Batterij* (de ontladen kWh; sinds later op 2026-11-17 met *bespaard* in plaats van de
  **afschrijving**, zie *Besparing is geen kosten*; de afschrijving:
  per uur kWh in de batterij na het laadverlies / capaciteit = cycli, keer aanschafprijs /
  aantal cycli; kolom `wear`, dezelfde cyclus als de sensor *Batterij cycli*; de kosten vallen
  dus in de uren van het opladen; sinds later op 2026-11-17 cycli opladen + ontladen × cyclusprijs, zie *Investering*). Statistieken `martha:battery_grid_import_cost` en
  `martha:battery_wear` (EUR, battery.py). Daaronder *Opladen van de batterij* (verzoek van de gebruiker, 2026-11-17; eerst *Opwek met
  batterij*), zoals *Opwek*, gestapeld *Naar het huis*,
  *Batterij opladen* (roze) en *Naar het net*; en *Lading* (lijn, kWh). *Net* en *Naar het net*
  zijn daar wat met de batterij nog uit of naar het net zou gaan (`import_after`, `export_after`
  in `solar_battery_1h`). Helemaal onderaan *Besparing sinds 11-11-2026* (verzoek van de
  gebruiker, 2026-11-13): hoeveel kWh uit de batterij kwam in plaats van uit het net
  (`solar_battery_from_battery`) en wat die uit het net hadden gekost, tegen de inkoopprijs van
  hun minuut (`solar_battery_from_battery_value`, kolom `discharged_value`); elk in totaal, als
  gemiddelde per dag over de gesimuleerde uren (`…_day`) en als dat gemiddelde keer 365 per
  jaar (verzoek van de gebruiker, 2026-11-13; volgt de seizoenen dus niet). Daaronder de
  **gemiste terugleververgoeding**: de geladen kWh tegen de netto terugleververgoeding van hun
  minuut (`price_export_net`, de contractinstelling *Terugleververgoeding*; kolom `charged_value`, `solar_battery_lost_feed_in`), en de **netto
  besparing** = wat het uit het net had gekost min die vergoeding (`solar_battery_net_saving`;
  verzoek van de gebruiker, 2026-11-14, met de vergoeding op 0,005 €/kWh). Bovenaan staat
  hoeveel kWh **uit de pv in de batterij** ging (`solar_battery_charged`, vóór de
  conversieverliezen; verzoek van de gebruiker, 2026-11-14): meer dan eruit kwam, en de gemiste
  vergoeding geldt voor die kWh, niet voor de ontladen kWh. Daaronder het **verlies door
  omvormers** (kolom `loss`, `solar_battery_loss`; verzoek van de gebruiker, 2026-11-14):
  geladen × (1 − rendement opladen) + ontladen × (1 / rendement ontladen − 1); geladen min
  verlies is ontladen plus wat er nog in de batterij zit; dat laatste staat als eigen rij
  *Nog in de batterij* tussen verlies en ontladen (`solar_battery_stored`, alleen een totaal),
  zodat de kWh-rijen sluiten (verzoek van de gebruiker, 2026-11-14). Elke rij heeft ook een kolom **Per
  cyclus** (verzoek van de gebruiker, 2026-11-14: om batterijen te vergelijken): het totaal
  gedeeld door het aantal volle cycli (`solar_battery_cycles`: wat in de batterij ging, na het
  verlies bij opladen, gedeeld door de opgeslagen capaciteit), dat onder de tabel staat.
  - **Simulatie** (`solar_battery_recompute()` in `solar.sql`): zoals
    `solar_simulate_battery()` minuut voor minuut over `solar_1m`, **vanaf 11-11-2026** (de dag
    dat de panelen gingen leveren, `solar_battery_start()`; verzoek van de gebruiker,
    2026-11-13) tot het laatste hele uur: laden met wat
    anders naar het net gaat, ontladen in plaats van inkopen, begrensd door vermogen en
    capaciteit, met het rendement opladen bij laden en het rendement ontladen bij ontladen. Met
    de **opgeslagen instellingen over alle data**, alsof de batterij er altijd was; per heel uur in `solar_battery_1h`
    (geladen, ontladen, lading gemiddeld/min/max). `battery.py` wist de statistieken in HA
    eerst (`recorder/clear_statistics`), zodat er geen uren van vóór de start blijven staan.
  - **In HA als externe statistieken** (keuze van de gebruiker, 2026-11-13; geen eigen kaart):
    `host/ha/battery.py` zet de uren met `recorder/import_statistics` in HA als
    `martha:battery_charge`, `martha:battery_discharge`, `martha:battery_grid_import`,
    `martha:battery_grid_export` (som) en `martha:battery_level` (gemiddelde). **Meteen na
    de knop** (verzoek van de gebruiker, 2026-11-13 en 2026-11-14; eerst een timer van
    5 minuten, daarna bij elke wijziging van een helper): de dienst `martha-battery.service`
    (`battery.py --watch`) kijkt elke 5 seconden of de knop gedrukt is, of de start of het uur
    veranderde (`/var/lib/martha/battery.state`), slaat bij een druk de instellingen op en
    rekent dan opnieuw (minder dan een seconde). HA ververst een open grafiek niet vanzelf:
    herladen.
    `setup_solar.py` draait het altijd aan het eind.
- **Datumkiezers** (verzoek van de gebruiker, 2026-11-11): HA's `energy-date-selection` met
  knoppen voor dag, week, maand en jaar en pijlen om te bladeren; elke grafiek heeft een eigen
  kiezer met een eigen `collection_key`, behalve waar grafieken één kiezer delen (Zonnepanelen en Levering samen,
  Batterij) (`COLLECTIONS` in `dashboards.py`). HA onthoudt de
  laatst gekozen periode per collectie in `localStorage` (`energy-default-period-_<key>`) en
  kent geen instelling voor een standaardperiode. Daarom zet de eigen resource
  `host/ha/www/martha-defaults.js` bij elke keer dat de frontend laadt de standaard: deze week
  voor *Gasverbruik*, vandaag voor *Opwek*, *Gebruik woning*, *Gebruik*, *Vermogen*, *Tapwater per uur* en de
  batterij. Dat
  hangt af van hoe HA's frontend die sleutel leest (gecontroleerd in 2026.9); werkt het na een
  update niet meer, dan beginnen de kiezers weer op vandaag.

### Thermostaat (Honeywell Lyric T6, HomeKit)
De kamerthermostaat is een Honeywell Lyric T6 met Apple HomeKit. Home Assistant praat er
**lokaal** mee via de ingebouwde integratie HomeKit Device (`homekit_controller`), zonder de
cloud van Honeywell/Resideo (C1a); die cloud-integratie vraagt internet en een eigen
API-sleutel. `host/ha/setup_thermostat.py --code <code>` koppelt hem via de config-flow-API.
De koppelcode staat op de sticker en komt niet in de repo (die is publiek, C23).
- HomeKit Device vindt accessoires via mDNS en laadt daarvoor **zeroconf**; dat is een bewuste
  uitzondering op C24 (keuze van de gebruiker, 2026-10-30). Ontdekte apparaten worden niet
  toegevoegd.
- Een HomeKit-accessoire heeft één eigenaar: hij mag niet ook in Apple Woning staan.
- De thermostaat moet op het hoofdnetwerk zitten (niet het gastnetwerk), anders ziet martha
  hem niet via mDNS. Hij meldt zich als `Tstat-XXXXXX._hap._tcp` (model `YT4710WF1003`).
  Vlak na het laden van zeroconf, of nadat hij net op het netwerk kwam, geeft de flow soms nog
  `no_devices`; het script probeert het daarom een paar keer.
- **Gekoppeld op 2026-10-30** (na verbinden met de wifi via de app Honeywell Home):
  `climate.tstat_34040c_lyric_t6_thermostat`.
- **Bovenaan Verwarming staan vierkantjes** (verzoek van de gebruiker, 2026-12-07;
  `setup_thermostat.squares()`): één met de buitentemperatuur (`heat_outdoor_temperature`) en
  één per kamer, eerst de woonkamer (de Honeywell) en dan elke radiatorkraan op naam, zonder
  onderscheid tussen hoofdletters (zo komt *Gang* direct na *Woonkamer*; verzoek van de
  gebruiker, 2026-12-07), met de
  huidige temperatuur en, als die is ingesteld, de doeltemperatuur (*doel 17,0 °C*; niet als de
  thermostaat uit staat, of een kraan op 5 °C of lager, waar de TRVZB dicht blijft). Drie op een
  rij, vierkant, in een `vertical-stack`, zodat `titled()` het raster niet voor de knoppen van de
  pagina aanziet en de terugknop onder de knoppen blijft. **Tik je op een kamer, dan scrollt de
  pagina naar zijn thermostaatkaart** (verzoek van de gebruiker, 2026-12-07). Daarom zijn de
  vierkantjes een eigen kaart (`host/ha/www/martha-room-square.js`, door `install.sh`
  geïnstalleerd en door `dashboards.write_resource()` geregistreerd): HA's markdown-kaart heeft
  geen tikactie, en HA kan niet naar een kaart op dezelfde pagina navigeren. De kaart zoekt bij
  een tik door de shadow roots de `hui-thermostat-card` van die entity die nu zichtbaar is (er
  zijn er twee per thermostaat, zie hieronder) en scrollt hem naar het midden van het scherm.
  Dat hangt af van interne namen van HA's frontend (`hui-thermostat-card`, `_config`); na een
  update van HA kan het stoppen, en dan doet een tik niets.
  **Heeft een kamer een eigen temperatuursensor, dan toont zijn vierkantje de temperatuur van
  die sensor** in plaats van die van de kraan (verzoek van de gebruiker, 2026-12-19; SONOFF
  SNZB-02D op ZHA, midden in de kamer; `setup_thermostat.room_sensors()`). Een sensor hoort bij
  een kraan via hun namen in HA: het apparaat *Temperatuur gang* bij *Thermostaat gang*
  (zonder onderscheid tussen hoofdletters), zijn entity met device class `temperature`. Is de
  sensor niet beschikbaar, dan staat er –. De kraan regelt op die sensor (zie *Een kraan regelt
  op de sensor in zijn kamer* onder Zigbee).
- **Onder de vierkantjes een staafdiagram met het gas per 5 minuten** (*Gas per 5 minuten*,
  alleen het laatste uur; verzoek van de gebruiker, 2026-12-10: per kleinste tijd die te laten
  zien is; `setup_thermostat.gas_graph()`). HA's `statistics-graph` met `period: 5minute` en de
  verandering van de gasmeter (P1, `gas_meter_reading`): al het gas, verwarming en tapwater
  samen. Kleiner kan niet: de gasmeter meldt elke 5 minuten, en 5 minuten is HA's kortste
  periode voor statistieken (bewaard 10 dagen). Komt een melding een paar seconden te laat, dan
  valt die in de volgende 5 minuten: één staaf 0 en de volgende dubbel zo hoog. In dezelfde
  `vertical-stack` als de vierkantjes. De kaart kent alleen `days_to_show` en begint
  `24 × days_to_show + 1` uur terug (HA 2026.9), en 0 betekent zijn standaard; daarom
  `days_to_show: 0.001`: een uur en anderhalve minuut. Verandert die berekening in een update van
  HA, dan toont hij een ander stuk.
- **Boven elke thermostaatkaart HA's eigen geschiedenisgrafiek** (`history-graph`, het laatste
  **uur**, `refresh_interval: 60`: elke minuut ververst; verzoek van de gebruiker, 2026-12-07):
  temperatuur, doeltemperatuur en de periodes waarin hij stookte, met HA's eigen kleuren (een
  uitzondering op C27, keuze van de gebruiker). Bij de woonkamer (`room_graph()`) staat eronder
  ook `sensor.heat_setpoint_source` (*Doel gewijzigd door*): een balk met wie de doeltemperatuur
  het laatst veranderde, *automatisering* of *hand* (verzoek van de gebruiker, 2026-12-07: in HA
  of op de thermostaat maakt niet uit). Die sensor (in `thermostat_schedule.yaml`) wordt bij
  elke nieuwe waarde van de doeltemperatuur `automatisering` of `hand`: de automatiseringen
  schrijven vlak vóór elke `climate.set_temperature` de waarde en de tijd in
  `input_text.heat_setpoint_auto`; is de nieuwe waarde die en minder dan 2 minuten oud, dan was
  het een automatisering. HA's `context` kan het niet: een automatisering met een tijdtrigger
  heeft geen parent-context, net als een wijziging op de thermostaat zelf. Zolang het schema in
  de thermostaat nog aan staat, telt een schakelmoment daarvan als *hand*. HA's grafiek toont
  4,5 °C van een dichte kraan en de korte uitschieters naar 7 en 6,5 °C bij het aanzetten van
  een kraan gewoon.
  **Tik je op zo'n grafiek, dan opent HA's eigen geschiedenispagina** van dezelfde entity's,
  vanaf **12 uur** geleden, met een terugknop; daar stel je de periode in met HA's eigen
  datumkiezer (verzoek van de gebruiker, 2026-12-15; `setup_thermostat.linked()`). HA's
  `history-graph` heeft geen tikactie (alleen de pijl in een titel, vanaf de uren die hij zelf
  toont), daarom een eigen kaart eromheen (`host/ha/www/martha-graph-link.js`): die vangt de tik
  af vóór de grafiek (anders opent een tik op de lijn ook het more-info-venster) en navigeert
  naar `/history?entity_id=…&start_date=…&back=1`, zoals HA's eigen link.
- **Eerder** (tot 2026-12-07) stond bovenaan één eigen grafiek van de Honeywell
  (`martha-thermostat-graph.js`): het laatste half uur, met de buitentemperatuur, eerst ook het
  gas voor verwarming op een tweede as, kort ook de kamers en kleine eigen grafieken per kraan,
  en tekens op de doeltemperatuur (stip: automatisering, vierkant: hand). De gebruiker koos voor
  de vierkantjes en HA's eigen grafieken; de kaart is weg (`install.sh` verwijdert het bestand,
  `dashboards.drop_resource()` de Lovelace-resource). HomeKit Device krijgt veranderingen als
  melding van de thermostaat en vraagt daarnaast elke minuut de waarden op; HA schrijft alleen
  een nieuwe state als er iets veranderde. LTSS bewaart `climate` al (`martha_storage.yaml`).
- **Thermostaatkaarten in de kleur van hun lijn tijdens het stoken** (verzoek van de
  gebruiker, 2026-12-07): stookt een thermostaat (`hvac_action` is `heating`), dan heeft zijn
  kaart een eigen kleur (de Honeywell amber, elke kraan de kleur van zijn kamer uit C27; eerst
  de kleur van zijn lijn in de eigen grafiek), anders HA's eigen kleuren. HA tekent de stand *verwarmen* en de actie *stoken* in
  dezelfde CSS-variabele (`--state-climate-heat-color`), dus een thema alleen kan het verschil
  niet maken: per thermostaat staan er twee kaarten, één met een eigen thema
  (`martha-stoken-<kleur>`, `themes/martha_heating.yaml`, door `setup_thermostat.py` geschreven
  uit `COLORS`; `configuration.yaml` laadt de map `themes/`), getoond zolang hij stookt, en één
  zonder, getoond als hij niet stookt (zichtbaarheid op het attribuut `hvac_action`).
- **De CV aanzetten vanuit HA** (verzoek van de gebruiker, 2026-11-29): onder de vierkantjes en
  het gas, de
  knoppen, de terugknop, de schakelaar *Slim stoken* en de grafiek van de woonkamer staat HA's
  eigen **thermostaatkaart** (*Thermostaat*, met de knoppen
  *Uit* en *Verwarmen*; `setup_thermostat.control()`). Zet je de doeltemperatuur boven de
  kamertemperatuur, dan vraagt de thermostaat om warmte en stookt de ketel en pompt hij warm
  water door de radiatoren. Daaronder staat per Zigbee-radiatorkraan een eigen thermostaatkaart
  (zie *Zigbee (ZHA)*). Via HomeKit biedt de thermostaat alleen de modus (`off`, `heat`) en
  de doeltemperatuur (5–35 °C); alleen de pomp laten draaien zonder te branden, of de
  aanvoertemperatuur zetten, kan zo niet. Daarvoor is een koppeling met de ketel zelf nodig; de
  CV-ketel is een **Vaillant ecoTEC plus VHR 25/32 CS/1-5 (N-NL) R3**, een hangende
  HR-combiketel uit 2019 (gebruiker, 2026-11-29 en 2026-10-19; typeplaatje, foto 2026-12-10).
  Van het typeplaatje, aardgas (G25.3): vermogen CV 3,5–24,9 kW bij 80/60 °C en 3,9–27,0 kW bij
  50/30 °C, belasting CV 3,7–25,5 kW en warm water 3,7–32,6 kW (Hi), warm water 15,1 l/min,
  max. 3 bar en 85 °C in de CV, 10 bar in het tapwater, 95 W elektrisch, NOx-klasse 6. De
  **installatie- en onderhoudshandleiding** (ecoTEC plus VHR../VHR S.., Vaillant-documentnummer
  0020282267, versie 08) staat op martha in `/var/lib/martha/docs/` (verzoek van de gebruiker,
  2026-12-10), net als de **gebruiksaanwijzing** (ecoTEC plus, 0020297516, versie 03); niet in
  de repo: die is openbaar, en de handleidingen zijn van Vaillant. Bronnen:
  `https://www.vaillant.nl/api/download/product/nl/_ecotec-plus_1410230.pdf` en
  `https://www.vaillant.nl/api/download/product/nl/_ecotec-plus_1387010.pdf`. Het zijn lokale
  kopieën: niet in de back-ups, en niet door `install.sh` gezet. Op het display
  stonden op 2026-12-10 de CV-aanvoertemperatuur 69 °C, warm water 60 °C en een druk van
  1,5 bar (foto van de gebruiker). Vaillant praat eBUS; OpenTherm alleen met een
  openTHERM-module (installatiehandleiding 5.8.6). Volgens die handleiding kan de ketel een
  aan/uit-thermostaat (5.8.7), een eBUS-regelaar (5.8.2), een thermostaat via de openTHERM-module,
  een eigen stooklijn (8.3.9) en een optionele communicatie-eenheid (5.8.10) hebben. Een koppeling
  vanuit HA: een eBUS-adapter met ebusd (een extra container, dus tegen C6). Het schema
  (dag- en nachttemperatuur) staat sinds 2026-12-06 in HA, niet meer in de thermostaat; zie
  *Schema van de thermostaat in HA*.

### Zigbee (ZHA)
Een **SONOFF Dongle Lite MG21** (EFR32MG21, EmberZNet-firmware, USB via een CP210x) is de
Zigbee-coördinator (gebruiker, 2026-12-04; nog zonder Zigbee-apparaten). HA praat ermee via de
ingebouwde integratie **ZHA** (Zigbee Home Automation): geen extra container, dus binnen C6, en
geen internet nodig (C1a). `host/ha/setup_zigbee.py` voegt hem toe via de config-flow-API.
- **Poort:** `/dev/serial/by-id/usb-SONOFF_SONOFF_Dongle_Lite_MG21_…-if00-port0`, het vaste
  pad (zie *Home Assistant-container*). Zonder `--port` kiest het script de enige adapter in
  `by-id` met een Zigbee-naam (`ZIGBEE`).
- **Netwerk:** ZHA herkent het radiotype zelf (EZSP) en vormt met de aanbevolen route een
  **nieuw netwerk**: kanaal, PAN ID en netwerksleutel kiest ZHA zelf. Ze staan in de stick
  en in `zigbee.db` in de config-map (SQLite van ZHA; C22 gaat alleen over de Recorder).
  Elke config-back-up (`martha-ha backup`) kopieert `zigbee.db` met de backup-API van SQLite.
  De netwerksleutel komt niet in logs of de repo. Herkent ZHA de stick niet, dan probeert het
  script EZSP met 115200 baud en software flow control.
- **Ontdekking (C24):** ZHA heeft `usb` (en `homeassistant_hardware`, `file_upload`) als vaste
  afhankelijkheid, dus USB-ontdekking draait. Van de aangesloten adapters matcht alleen de
  stick zelf (de FTDI-kabel van de P1-meter niet); die melding breekt af zodra een ZHA-entry
  hetzelfde `by-id`-pad heeft, en `setup_zigbee.py` gooit de melding van vóór de entry weg.
- **Gekoppeld op 2026-12-04:** EZSP op het `by-id`-pad, **kanaal 25**, PAN ID `0x0345`.
  ZHA geeft de entry zelf een lege titel; HA toont dan de naam van de integratie.
- **Apparaten:** een **SONOFF TRVZB** (radiatorkraan, 2026-12-05; ZHA-quirk
  `zhaquirks.sonoff.trvzb`, `climate.sonoff_trvzb_thermostaat`), op een Danfoss RA-kraan met de
  RA-adapter, in plaats van een Danfoss RA 2000-kop. Gekoppeld via `zha/devices/permit`. In HA
  heet hij *Thermostaat gang* (naam gegeven door de gebruiker). Op 2026-12-05 kwamen er een
  tweede, derde en vierde TRVZB bij, elk met in HA de naam van de kamer waar hij hangt (de naam staat niet hier: de
  repo is publiek, C23).
- **Een kraan opent bij 0,2 °C onder zijn setpoint** (`temperature_control_accuracy` op −0,2,
  op elke TRVZB gezet op 2026-12-13 na een vraag van de gebruiker; af fabriek −1,0). Met −1,0
  ging een kraan pas open bij 1 °C tekort: in de nacht van 2026-12-12 schommelde een kamer op
  17 °C tussen 16,0 en 17,0 °C, elke twee uur zo'n 55 minuten onder 17, terwijl
  `heat_radiator_demand` al bij 0,1 °C tekort vraag zag. −0,2 is het kleinste dat de kraan
  toestaat. Het staat in de kraan zelf, niet in een script: een gereset of nieuwe kraan staat
  weer op −1,0. Eén kraan had ook een `lokale temperatuurcompensatie` van −1,0 °C (mat 1 °C
  lager dan zijn sensor), zo sinds ten minste 2026-12-07; op 2026-12-19 op 0 gezet (verzoek van
  de gebruiker: hij regelt op een kamersensor, en met die sensor telde de correctie al niet
  mee). Elke kraan staat nu op 0; martha's scripts zetten het niet.
  Met firmware 1.4.9 (door de gebruiker bijgewerkt op 2026-12-14; een bekend probleem van de
  TRVZB) werkt −0,2 ook echt: in de nacht van 2026-12-14 opende een kraan bij 0,2 °C tekort en
  sloot hij op het setpoint; daarvoor deed hij met −0,2 hetzelfde als met −1,0. De update zette
  de instelling op elke kraan terug op −1,0; daarna opnieuw op −0,2 gezet.
- **Een kraan regelt op de sensor in zijn kamer** (verzoek van de gebruiker, 2026-12-19;
  automatisering `heat_valve_room_sensor` in `radiators.yaml`): een SONOFF SNZB-02D (temperatuur
  en luchtvochtigheid, ZHA, gekoppeld via `zha/devices/permit`) midden in de kamer, in plaats van
  de meting van de kraan vlak bij de radiator. Sensor en kraan horen bij elkaar via hun namen in
  HA: *Temperatuur gang* bij *Thermostaat gang*, zonder onderscheid tussen hoofdletters, zodat
  een nieuw paar vanzelf meedoet. De TRVZB neemt de waarde via zijn eigen instelling
  (`number …_external_temperature_sensor_value`) en gebruikt die zolang de schakelaar
  `…_external_temperature_sensor` aan staat; zijn `climate`-entity meldt dan die waarde als zijn
  temperatuur, dus `heat_radiator_demand` volgt mee. Elke minuut schrijft de automatisering een
  nieuwe waarde van de sensor naar de kraan als die verschilt, elke 30 minuten en bij het starten
  van HA hoe dan ook, zodat de kraan een verse waarde houdt. Is de sensor niet beschikbaar, dan
  zet ze de schakelaar uit en regelt de kraan weer op zijn eigen meting. De sensor meldt alleen
  bij genoeg verandering of na een tijd, dus de kraan kan een paar minuten achterlopen. De
  automatisering telt 0,005 op bij wat ze schrijft: ZHA en de kraan kappen af, waardoor 17,9 als
  17,8 terugkwam en elke minuut opnieuw geschreven werd (hersteld 2026-12-22).
- **"Uit" is bij een TRVZB regelen op zijn vorstbeveiliging** (`frost_protection_temperature`, af
  fabriek 7 °C), niet dicht. Bij één kraan stond die sinds 2026-12-19 op 35 °C (oorzaak onbekend;
  martha's scripts zetten hem niet), waardoor hij in "uit" open stond en de kamer te warm werd;
  op 2026-12-22 teruggezet op 7 °C. Meldt een kraan `off` met `hvac_action: heating`, kijk dan
  daar.
- **Op Verwarming** (verzoek van de gebruiker, 2026-12-05): onder HA's thermostaatkaart van de
  Honeywell (*Thermostaat*) een eigen **thermostaatkaart per radiatorkraan**, met de naam van het
  apparaat in HA en de knoppen *Uit* en *Verwarmen* (`setup_thermostat.radiators()`: elke
  `climate`-entity van ZHA). Een nieuwe kraan krijgt zo vanzelf een kaart bij de volgende keer
  dat de dashboards geschreven worden.
- **Ketel aan voor de radiatorkranen** (verzoek van de gebruiker, 2026-12-05;
  `host/ha/packages/radiators.yaml`, door `setup_thermostat.py` gezet met de Honeywell ingevuld):
  de kranen openen en sluiten alleen; de ketel stookt als de Honeywell in de woonkamer warmte
  vraagt. `binary_sensor.heat_radiator_demand` staat aan zolang minstens één kraan die aan staat
  (elke `climate`-entity van ZHA) minder meet dan zijn ingestelde temperatuur (attribuut
  `kamers`), met 2 minuten vertraging bij aan en 5 bij uit, zodat een meting rond het setpoint
  de Honeywell niet heen en weer zet. Gaat hij aan, dan onthoudt de automatisering
  *Ketel aan voor de radiatorkranen* de stand en het setpoint van de Honeywell
  (`input_text.heat_radiator_restore`, `stand;setpoint;verhoogd naar;tekort`) en zet hem op de
  **woonkamertemperatuur + 0,5 °C**, naar boven afgerond op 0,5, nooit lager dan hij stond, en
  van uit naar verwarmen. Zo stookt de ketel en warmen de andere kamers op. Is dat niet genoeg, dan gaat hij
  **opnieuw 0,5 °C omhoog**. "Niet genoeg" betekent: wat de te koude kranen samen tekortkomen
  (`tekort`) is in **30 minuten** niet met minstens
  0,2 °C kleiner geworden; elke 30 minuten begint een nieuwe meting. Naar de Honeywell zelf
  kijken werkt niet. Vlak bij het setpoint meldt hij via HomeKit het setpoint zelf als
  kamertemperatuur (in de geschiedenis urenlang precies 16 of 18,5 °C, gelijk aan de
  instelling; na een verhoging naar 19,5 meteen 19,5); een versie die daarnaar keek ging op
  2026-12-05 twee keer onterecht naar 20 °C. En om zijn setpoint vast te houden stookt hij elke
  ~10 minuten even (1 tot 5 minuten, al naar gelang de kou), dus een regel "20 minuten niet
  gestookt" kwam nooit; een kamer koelde zo een uur lang af van 16,5 naar 16,0 °C
  terwijl de Honeywell op 19 bleef staan (2026-12-05). Opnieuw verhogen is een verzoek
  van de gebruiker (2026-12-05), tot hoogstens **21 °C** (`max_setpoint`, een eigen
  keuze als vangnet: een kapotte of slecht geplaatste kraan zou de woonkamer anders steeds
  warmer stoken). Gaat de sensor uit, dan zet hij de Honeywell terug, tenzij het setpoint
  intussen met de hand is veranderd (dan heeft iemand het overgenomen). Een temperatuur die
  op de kraan zelf wordt ingesteld (de draaiknop) telt net zo: ZHA meldt hem. De
  automatisering kijkt bij elke verandering van de sensor, van de woonkamertemperatuur
  (HomeKit Device vraagt die elke minuut op), **elke minuut** (verzoek van de gebruiker,
  2026-12-05; eerst elke 5 minuten) en bij een herstart van HA. Op Verwarming staat onder de
  kaart *Thermostaat* klein wanneer hij voor het laatst keek (`last_triggered`,
  `setup_thermostat.last_check()`), en onder elke thermostaatkaart (Honeywell en elke kraan)
  wanneer die voor het laatst is bijgewerkt (`last_update()`), als *om 15:41 (2 min
  geleden)*, elke minuut opnieuw getoond. Bij de Honeywell is dat *Laatste verandering*
  (`last_reported`): ZHA en HomeKit Device schrijven alleen een nieuwe state als een waarde
  veranderde, dus een melding of uitlezing met dezelfde waarden verschuift `last_reported` niet
  (gezien 2026-12-07: een kraan die uit stond, 70 minuten). HomeKit Device leest de Honeywell
  zelf elke minuut uit, ook als hij uit staat. Bij een kraan is het *Uitgelezen om …*:
  **`poll_valves.py` leest elke minuut de temperatuur van elke kraan uit** (verzoek van de
  gebruiker, 2026-12-07: alles elke minuut ophalen, ook als een thermostaat uit staat; een
  kraan meldt zelf alleen als zijn temperatuur genoeg veranderde). HA heeft geen actie om in
  een automatisering een Zigbee-attribuut te lezen (`homeassistant.update_entity` doet bij een
  ZHA-climate niets), dus is het een script op martha (`martha-valves.timer`, elke minuut,
  `martha-valves.service`, als root met het admin-token) dat via HA's websocket
  `zha/devices/clusters/attributes/value` het attribuut `local_temperature` van het cluster
  Thermostat (0x0201) leest; ZHA neemt een nieuwe waarde dan meteen over. Vier kranen duren
  samen ~4 seconden. Wanneer elke kraan is uitgelezen staat in de attributen van
  `sensor.radiator_valves_polled` (via de REST-API gezet, dus na een herstart van HA weg tot de
  volgende minuut). Het kost wat extra batterij van de kranen: een Zigbee-vraag per minuut. Het
  script logt alleen fouten (een kraan die niet bereikbaar is). Ervoor staat bij een thermostaat met een
  batterij het **batterijniveau** (*Batterij 84% · Laatste melding …*; verzoek van de
  gebruiker, 2026-12-07; `setup_thermostat.batteries()`: de sensor met device class
  `battery` van hetzelfde apparaat). De kranen hebben er een via ZHA; de Honeywell meldt via
  HomeKit geen batterij.
  **Op Verwarming** staat onder de kaart *Thermostaat*, alleen zolang hij verhoogd is, een
  melding dat dat automatisch gebeurde, naar hoeveel, van hoeveel, voor welke kamers, en dat
  hij vanzelf teruggaat (`setup_thermostat.boost_notice()`, verzoek van de gebruiker). Direct
  onder de terugknop, boven de kaart *Thermostaat* (verzoek van de gebruiker, 2026-12-06), staat
  de schakelaar **Slim stoken voor de radiatorkranen** (`input_boolean.heat_radiator_boost`,
  verzoek van de gebruiker, 2026-12-06): uit verhoogt de automatisering niets meer en zet een
  verhoogde Honeywell meteen terug, zoals wanneer alle kranen warm zijn. Uitzetten vraagt eerst
  een bevestiging die dat zegt (verzoek van de gebruiker); aanzetten niet. Daarom twee
  tegelkaarten, één per stand (`setup_thermostat.boost_switch()`): een bevestiging in HA geldt
  anders voor beide richtingen. Een nieuwe `input_boolean` begint uit; `setup_thermostat.py`
  zet hem de eerste keer aan en zet de automatisering zolang uit, anders zou die hem voor uit
  aanzien en de Honeywell terugzetten. Daarna onthoudt HA de stand.
- **Woonkamer dicht** (verzoek van de gebruiker, 2026-12-13; `input_boolean.heat_living_closed`,
  een schakelaar onder *Slim stoken*, zonder bevestiging): de gebruiker draait de radiatoren in
  de woonkamer met de hand dicht, meestal 's nachts, en zet dit aan en uit. Dan is de Honeywell
  alleen nog de schakelaar van de ketel voor de kranen:
  - een verhoging gaat **meteen naar 21 °C** (`max_setpoint`) in plaats van naar de
    woonkamertemperatuur + 0,5. Een halve graad boven de kamer stookt de Honeywell met
    tussenpozen, en de kamer koelt toch af (nacht van 2026-12-12: van 18,5 naar 16,5 °C met de
    Honeywell op 20–21 °C). Gaat hij aan terwijl de Honeywell al verhoogd is, dan gaat die
    meteen naar 21 °C;
  - zonder verhoging geeft het schema **5 °C**, de laagste stand van de Honeywell, zodat de
    ketel niet stookt voor radiatoren die dicht zijn (dan zou al het water door de bypass gaan
    en de ketel pendelen). Na een verhoging gaat de Honeywell terug naar die 5 °C.
  - Uit: het schema geeft meteen weer de temperatuur van de periode waarin het is. Een
    verhoging van 21 °C blijft tot alle kranen warm zijn.

  - **Hooguit één van de twee aan** (verzoek van de gebruiker, 2026-12-13, zodat ze elkaar niet
    bijten; automatisering *Woonkamer dicht of slim stoken*): *Woonkamer dicht* aan zet *Slim
    stoken* uit, *Slim stoken* aan zet *Woonkamer dicht* uit, en *Woonkamer dicht* uit (met de
    hand of door het schema) zet *Slim stoken* weer aan. De automatisering *Ketel aan voor de
    radiatorkranen* werkt voor allebei; pas als beide uit staan zet hij een verhoogde Honeywell
    terug. Na een schakelaar wacht hij 3 seconden voordat hij kijkt: tussen *Woonkamer dicht* uit
    en *Slim stoken* aan staan ze even allebei uit, en bij *Woonkamer dicht* aan schrijft het
    schema eerst de stand om naar terug te gaan.
  - **Volgens schema** (verzoek van de gebruiker, 2026-12-13;
    `input_boolean.heat_living_closed_scheduled`, een derde schakelaar, de eerste keer aan gezet
    door `setup_thermostat.py`): het schema zet *Woonkamer dicht* aan op de nachttijd en uit op
    de dagtijd, en meteen voor de huidige periode als de koppeling aangaat. Daartussen zijn
    beide schakelaars met de hand te bedienen; het schema grijpt pas weer in op het volgende
    schakelmoment.

  Een nieuwe *Woonkamer dicht* begint uit.
- **Schema van de Honeywell in HA** (2026-12-06): het schema staat niet meer in de thermostaat
  maar in HA, zodat de automatisering een schakelmoment kan onderscheiden van een wijziging
  met de hand; zie *Schema van de thermostaat in HA*.
- **Alleen de koppeling** (C24): geen apparaten, dashboards of automatiseringen. Apparaten
  koppel je in HA onder *Instellingen → Apparaten en diensten → Zigbee Home Automation →
  Apparaat toevoegen*.

### Schema van de thermostaat in HA
**Beslissing** (keuze van de gebruiker, 2026-12-06): het schema van de Honeywell in de woonkamer
staat in HA (`host/ha/packages/thermostat_schedule.yaml`, automatisering *Schema thermostaat
woonkamer*, door `setup_thermostat.py` gezet met de Honeywell ingevuld), niet meer in de
thermostaat zelf. De gebruiker koos dit onder de voorwaarde dat via de API niet te zien is of
het schema van de thermostaat in gebruik is. Dat is zo: zie *Waarom*.

**Schema**, overgenomen uit de geschiedenis van de thermostaat (2026-11-26 tot 2026-12-06):
elke dag **18,5 °C vanaf 04:30**; **16 °C vanaf 19:30** op werkdagen en vanaf **23:00** op
zaterdag en zondag. Wijzigingen op onronde tijden (bv. 2026-11-30 02:55 naar 20 °C) zijn als
handwerk beschouwd en niet overgenomen.

**Op Verwarming te zien en aan te passen** (verzoek van de gebruiker, 2026-12-06): de kaart
*Schema woonkamer* (`setup_thermostat.schedule()`, onder de melding van de verhoging) met
*Dag vanaf*, *Dagtemperatuur*, *Nacht vanaf (ma–vr)*, *Nacht vanaf (za–zo)* en
*Nachttemperatuur*: helpers (`input_datetime.heat_schedule_*`,
`input_number.heat_schedule_*_temperature`, 5–25 °C in stappen van 0,5). Twee periodes, zoals
het schema in de thermostaat had: dag en nacht, met een eigen begin van de nacht voor het
weekend. Een wijziging geldt **meteen** voor de periode van nu (state-trigger; niet als een
helper na een herstart terugkomt), daarna op elk schakelmoment. De nacht moet na het begin
van de dag beginnen, op dezelfde dag (dus niet na middernacht). Nieuwe helpers beginnen in HA
op 00:00 of hun minimum; `setup_thermostat.py` geeft ze de eerste keer de waarden hierboven
(`DEFAULTS`) en zet beide automatiseringen zolang uit. Daarna onthoudt HA wat de gebruiker
instelt; een deploy verandert dat niet.

**Waarom.**
- *Ketel aan voor de radiatorkranen* (zie *Zigbee (ZHA)*) verhoogt de Honeywell zolang een
  radiatorkraan zijn temperatuur niet haalt. Verandert iemand intussen het setpoint, dan
  beschouwt de automatisering dat als **overname** en verhoogt ze niet meer (verzoek van de
  gebruiker, 2026-12-05: "verander je de temperatuur zelf, dan blijft die staan").
- Een schakelmoment van het **eigen schema van de thermostaat** ziet er voor HA precies zo uit
  als een wijziging met de hand: HA ziet alleen dat het setpoint veranderde, zonder gebruiker
  of automatisering van HA erachter (`context`).
- **Via HomeKit is het schema niet te zien.** De thermostaat (Lyric T6, firmware 6.0.1) biedt
  alleen de standaardkenmerken van een HomeKit-thermostaat: huidige en gewenste stand
  (uit/verwarmen), huidige en gewenste temperatuur en de eenheid, plus een onleesbaar
  fabriekskenmerk met de firmwareversie. Er is geen kenmerk voor schema, hold of programma
  (gecontroleerd in de diagnose van HomeKit Device, 2026-12-06).
- **Gevolg in de nacht van 2026-12-05:** de Honeywell stond op 20,5 °C voor een koude kamer.
  Om 21:34 werd hij buiten HA om lager gezet, en om 23:00 zette het nachtprogramma hem op
  16 °C. Beide golden als overname. De automatisering verhoogde de hele nacht niet meer en de
  kamer zakte van 16,7 naar 14,4 °C bij 17 °C ingesteld (tekort opgelopen tot 3,3 °C). Pas het
  ochtendprogramma (04:30, 18,5 °C) liet de ketel weer stoken. Ook zonder de wijziging om 21:34
  was het om 23:00 zo gegaan.
- Een schakelmoment uit HA is wel herkenbaar. Staat de Honeywell verhoogd voor de kranen, dan
  wordt het nieuwe setpoint van het schema de stand om naar terug te gaan
  (`input_text.heat_radiator_restore`, tweede deel). De Honeywell blijft verhoogd, of gaat naar
  het setpoint van het schema als dat hoger is, tot alle kranen warm zijn. Zonder verhoging
  zet het schema gewoon het setpoint, alleen als de Honeywell op verwarmen staat.

**Niet gekozen.**
- *Overname laten gelden tot de volgende keer dat alle kranen warm zijn* (zoals het was): dan
  overstemt elk nachtprogramma de kranen, zoals in de nacht van 2026-12-05.
- *Een wijziging alleen als overname voor de woonkamer zien en daarvandaan verder verhogen*:
  dan blijft een wijziging met de hand niet staan, tegen het verzoek van de gebruiker in.
- *Schakelmomenten herkennen aan ronde tijden*: onbetrouwbaar; een wijziging met de hand kan
  op hetzelfde moment vallen, en het schema in de thermostaat kan veranderen zonder dat HA het
  weet.
- *De cloud van Honeywell/Resideo*: niet onderzocht of die laat zien of het schema of een hold
  actief is. Hij vraagt internet en een API-sleutel, en HA moet zonder internet werken (C1a,
  zie *Thermostaat*).

**Gevolgen.**
- **De gebruiker moet het schema in de thermostaat zelf uitzetten** (menu van de thermostaat
  of de app Honeywell Home); dat kan niet via HomeKit. Zolang het aan staat, schakelen beide
  op dezelfde tijden en telt een schakelmoment van de thermostaat nog als overname.
- Een wijziging met de hand blijft staan tot het volgende schakelmoment van het schema; dan
  geldt het schema weer, zoals in de thermostaat. Staat de Honeywell uit, dan laat het schema
  hem uit.

### CV-ketel tegen warmtepomp
Ontwerp, rekenmodel en beslissingen (W1–W9): [docs/warmtepomp.md](docs/warmtepomp.md). In het
kort: dezelfde opzet als de zonnepanelen. `host/db/heat.sql` rekent per minuut (`heat_1m`) uit
wat het gas van de P1-meter met de CV-ketel kost, en wat dezelfde warmte zou kosten met een
volledig elektrische warmtepomp (COP uit een Carnot-model op een stooklijn, de buitentemperatuur
van de weer-entity), elk met de contractprijs en met de marktprijs (Nord Pool, en EnergyZero voor
gas via een REST-sensor). Warm water wordt herkend in de 5-minutendata van de gasmeter. Alle aannames zijn helpers (`input_number.heat_*`); hun
tekst en standaardwaarde staan in de tabel `heat_param`. Het dashboard Verwarming (C25) toont de
berekening van één minuut met zijn getallen en elke aanname met hoe hij te verfijnen is.
De jaarprognose gebruikt het gemeten warmteverlies en een referentiejaar (2019, Open-Meteo,
CC BY 4.0; data met licentie mag in de repo, C23).

### Boilervat (simulatie)
Een opzet (verzoek van de gebruiker, 2026-11-16, naar het voorbeeld van de pagina Batterij): een
boilervat dat met het zonne-overschot wordt opgewarmd door een element (COP 1: 1 kWh stroom geeft
1 kWh warmte), om in te schatten hoeveel liter nodig is. De gebruiker stelt de liters in; de
pagina geeft de **servicegraad**: het deel van de warmte voor tapwater dat uit het vat kwam.
- **Model** (`heat_boiler_recompute()` in `host/db/heat.sql`): per minuut over `heat_1m` vanaf
  de eerste meting (`heat_boiler_start()`, 08-10-2026) met een **leeg vat** tot het laatste hele
  uur (verzoek van de gebruiker, 2026-11-16; eerst vanaf 11-11-2026, toen de panelen gingen
  leveren). Vóór 11-11-2026 was er geen overschot, dus bleef het vat leeg.
  Opwarmen met het overschot (`export_kwh`, los van de batterij), nooit sneller dan het
  vermogen van het element en nooit voller dan het vat: inhoud × 0,001163 kWh/(L·K) × (maximale
  temperatuur − 10 °C koud water). Het vat is **voorverwarmer van de CV-ketel**: de warmte voor
  tapwater (`q_dhw`, uit de herkenning: gas × verbrandingswaarde × rendement bij warm water)
  komt eerst uit het vat, de rest stookt de CV. Warmteverlies: de instelling (vol vat, per dag)
  naar verhouding van de warmte in het vat. Aannames van deze opzet: het vat is overal even warm
  en elke warmte in het vat telt, hoe weinig ook.
- **Geld** (verzoek van de gebruiker, 2026-11-16): bespaard op gas = de m³ die de CV niet stookt
  × de gasprijs van die minuut; gemiste terugleververgoeding = de kWh in het vat × `p_export`
  (zoals bij de batterij en de warmtepomp: de terugleververgoeding, ook in 2026); netto
  besparing = het verschil; kosten tapwater zonder vat = al het gas, met vat = het gas dat
  overblijft + de gemiste terugleververgoeding.
- **Instellingen** (`input_number.boiler_volume`, `_power`, `_temp`, `_loss`; standaard 100 L,
  2 kW, 60 °C, 1 kWh per dag) tellen pas na **Opslaan en herberekenen**
  (`input_button.boiler_apply`), net als bij de batterij: `host/ha/boiler.py` (dienst
  `martha-boiler.service`, `--watch`) bewaart ze in `heat_boiler_saved`, rekent opnieuw
  (`heat_boiler_1h`, hele uren) en zet de uren als externe statistieken in HA
  (`martha:boiler_*`); ook elk nieuw uur. `setup_heat.py` maakt de helpers en draait het met
  `--force`.
- **Tapwater in liters** (`demand_l`, statistiek `martha:boiler_tapwater`; verzoek van de
  gebruiker, 2026-11-16): al het warme water (`q_dhw`) in dezelfde maat, voor de eerste grafiek op
  Tapwater, zodat het te vergelijken is met de inhoud van het vat en wat het vat leverde. Het komt
  uit dezelfde berekening, dus alleen hele uren en vanaf de eerste meting; het hangt af van de
  ingestelde temperatuur van het vat.
- **Pagina Berekening** op Tapwater (*Berekening liters*; verzoek van de gebruiker, 2026-11-16):
  hoe de liters uit de gasmeter komen, in vier stappen (gas voor tapwater herkennen; × de
  verbrandingswaarde × het rendement bij warm water = warmte; warmte per liter = 0,001163 ×
  (temperatuur van het vat − 10 °C); liters = warmte ÷ warmte per liter), met gisteren als
  voorbeeld en de huidige parameters (sensor `heat_dhw_litres`, `heat_dhw_litres_example()`),
  plus hoe Boilervat dezelfde maat gebruikt en de kanttekeningen (liters van de temperatuur van
  het vat, niet douchewater van 40 °C; aannames; herkenning; temperatuur van het vat). De warmte
  per liter staat in `heat_boiler_per_l()`, ook gebruikt door de simulatie.
- **Pagina Boilervat** op Tapwater, met één datumkiezer (standaard vandaag): eerst *Tapwater uit
  het vat*, hoeveel liter het vat als tapwater leverde (per uur, liters op de maximale
  temperatuur: de warmte uit het vat / (0,001163 × (maximale temperatuur − 10 °C)),
  `delivered_l`; verzoek van de gebruiker, 2026-11-16), dan *Warm water in het vat* (liters op de
  maximale temperatuur, dezelfde maat), dan *Overschot met boilervat* (*Naar boilervat*, *Naar het net*) en *Tapwater met
  boilervat* (*Uit boilervat*, *Uit gas*), in de kleuren van C27; dan de instellingen, de knop, de
  werking en de tabel *Servicegraad sinds* de eerste meting (met onder *Uit het boilervat* de
  liters als tapwater) (sensor `heat_boiler`,
  `heat_boiler_summary()`, de waarden als attributen).

### Back-ups en deploy (alleen productie)
De agent-laag (Hermes in NemoClaw, martha-gate, staging en goedkeuren in de Companion-app) is
op 2026-10-30 geschrapt (keuze van de gebruiker); de git-historie bewaart het ontwerp. Er is
alleen productie.
- **Een deploy gaat met `deploy.ps1`** op Windows (PowerShell 5.1) of met `deploy-local.sh` op
  martha (zie onder); martha doet geen `git pull` (C1). Het script:
  1. weigert bij niet-gecommitte of niet-gepushte wijzigingen, en neemt de korte hash van `HEAD`
     (10 tekens);
  2. leest de vorige deploy-commit uit `/var/lib/martha/deployed`, en kiest uit de diff sindsdien
     of er ook een database-dump komt (`host/db/` of een setup-script gewijzigd) en welke
     setup-scripts draaien. Is de vorige deploy onbekend, dan wel een dump en geen scripts,
     tenzij `-Setup` ze noemt. `setup_solar` draait met `--inverter` als `/etc/martha/inverter`
     bestaat (het IP-adres van de ShineLink). De dashboards draaien alleen apart als er geen ander script draait (elk script
     schrijft ze aan het eind);
  3. kopieert alleen `host/` met `scp` naar `~/martha-deploy` (geen `offline/`);
  4. draait `host/deploy.sh` met sudo in een sessie met terminal (`ssh -tt`). De andere
     ssh-aanroepen krijgen `-n`, zodat alleen sudo stdin leest. `deploy.sh` installeert eerst
     `martha-ha`, maakt `martha-ha backup <commit>` (en `backup-db <commit>`), draait
     `install.sh --host-only` en de setup-scripts (sinds 2026-12-05 ook `setup_thermostat`, bij een
  wijziging van `setup_thermostat.py` of `packages/radiators.yaml`), en zet bij een fout de config terug met
     `martha-ha restore <commit>`. Daarna schrijft hij de commit naar `deployed`.
- **Of met `deploy-local.sh`** vanuit een clone op martha zelf (`/home/david/martha`; zo
  deployt Claude als die op martha draait, verzoek van de gebruiker, 2026-11-13). Dezelfde
  keuze van scripts als `deploy.ps1`, maar in plaats van `scp` pakt het
  `host/` van de commit uit met `git archive` naar een tijdelijke map (nooit de werkkopie), en
  draait daar `host/deploy.sh` met sudo. Het sudo-wachtwoord komt niet in de repo of in een
  bestand: Claude krijgt het in de sessie en geeft het op stdin aan het script, dat zonder
  terminal `sudo -S` gebruikt (de cache van `sudo -v` geldt per terminal). Het script weigert
  alleen niet-gecommitte wijzigingen en deployt ook commits die nog niet gepusht zijn (met een
  melding), dus een deploy heeft geen internet nodig.
- **Martha pusht zelf naar GitHub** (keuze van de gebruiker, 2026-12-28; daarvoor haalde de
  gebruiker de commits op Windows op). Met een deploy key die alleen voor deze repo geldt
  (`~/.ssh/github_martha_deploy`, nooit in de repo; `core.sshCommand` en de push-URL staan in de
  git-config van de clone). **Force-pushen en branches verwijderen kan niet**: de ruleset *master
  beschermen* op GitHub blokkeert dat voor alle branches en voor iedereen, want een deploy key kan
  dat zelf niet beperken. Naam en e-mail staan in de git-config van de clone.
- **`install.sh --host-only`**: geen apt, geen images, geen LTSS, wheels of Grott uit de bundle,
  `.env` blijft staan en HA wordt niet gestopt. Wel de host-bestanden, het schema, de services en
  het opruimen hieronder. Een nieuwe versie van Docker, HA of TimescaleDB gaat via de volledige
  `install.sh` (route B). Is `docker-compose.yml` gewijzigd, dan maakt `up -d` de HA-container
  opnieuw aan; `install.sh` wacht daarom (sinds 2026-12-04) tot HA weer antwoordt, voordat
  `cleanup-legacy` en de setup-scripts zijn API gebruiken. De wachtlus op de recorder-tabellen
  is bij een bestaande database meteen klaar, en de eerste deploy met de mount van
  `/dev/serial` liep daardoor vast op *connection refused* (en zette de config terug).
- **`martha-ha`** (`host/martha_ha.py`, Python-stdlib):
  - `backup [label]`: `tar.zst` (Python 3.14 `tarfile`) van de hele config-map, ook `secrets.yaml`
    en `.storage`, zonder `deps`; SQLite-bestanden via de online backup-API. Bestandsnaam
    `config-<YYYY-MM-DD_HHMMSS>-<label>.tar.zst`, ongeveer 90 KB.
  - `backup-db [label]`: `pg_dump -Fc` als `db-<tijd>[-<label>].pgdump` (ongeveer 32 MB op
    2026-10-30), elke nacht om 03:30 via `martha-backup-db.timer` (label `nightly`).
  - `restore <commit|label|bestand>`: de nieuwste config-back-up met die commit of dat label (een
    korte en een lange hash passen op elkaar). HA stopt, de huidige map gaat opzij als
    `config.before-restore-<tijd>`, de back-up wordt uitgepakt, HA start en de health-check
    draait. Leest ook het oude formaat `ha-*.tar.zst`, en neemt daaruit alleen de config.
  - `restore-db <dump>`: hernoemt de huidige database naar `homeassistant_before_restore_<tijd>`
    en laadt de dump in een nieuwe, met `timescaledb_pre_restore()`/`post_restore()` (getest op
    martha, 2026-10-07: hypertables, continuous aggregates en policies komen terug). Haalt de dump
    ook uit een oude `ha-*.tar.zst`.
  - `token`: logt interactief in via de login-flow (`/auth/login_flow`) en maakt het long-lived
    token `martha-root` in `/etc/martha/ha-root.env` (0600), dat de setup-scripts gebruiken. Dit
    vervangt `setup-gate` (zonder gate-gebruiker, staging-token of notify-service).
  - `check` (`check_config` op de huidige config) en `status` (laatste back-ups, vrije ruimte).
    Elke wijzigende opdracht neemt een flock; een tweede wacht op zijn beurt.
- **De setup-scripts schrijven hun packages met `put_files()`**: eerst `check_config` in een
  wegwerpcontainer (`--network none`) op een kopie met de nieuwe bestanden, dan schrijven,
  herladen (alleen automations, scripts, scenes, blueprints) of herstarten, en de health-check op
  de log. `check_config` vangt niet alles: een ongeldige automation-trigger meldt HA pas bij het
  opstarten ("has been disabled"), daarom leest de health-check de log op `FATAL_LOG`. Faalt hij,
  dan komen de vorige bestanden terug en herstart HA. Elk script maakt vooraf zelf een back-up
  (`before-p1`, `before-solar`, `before-heat`).
- **`packages/martha_storage.yaml`** (ADR-001) is van `install.sh` (alleen neergezet als hij
  ontbreekt; `setup_solar.py` past alleen de LTSS-include aan). `check_config` krijgt
  `/opt/homeassistant/pydeps` mee, zodat LTSS te importeren is.
- **Opruimen van de agent-laag** door `install.sh` (idempotent, uitgevoerd op 2026-10-30): de
  services `martha-gate`, `martha-ha` (de daemon) en `martha-staging-proxy`, de staging-container
  en het netwerk `martha-staging`, user en groep `martha-gate`, `gate.env`, `staging/`,
  `proposals/` en `NOTIFY_SERVICE` in `ha-root.env`. `martha-ha cleanup-legacy` zet
  `ha-config.git` als `ha-config-git-<tijd>.tar.zst` bij de back-ups en verwijdert hem, haalt
  `packages/martha_gate.yaml` (met een herstart) en `martha_gate_secret` weg, en verwijdert de
  HA-gebruiker "Martha gate". NemoClaw en OpenShell (geïnstalleerd als `david`) ruimt
  `install.sh` niet op. Bestaande back-ups blijven staan.

## Open punten
- **Zonnepanelen** (vanaf 2026-10-23): ontwerp staat (zie *Zonnepanelen*), bouw in 6 fasen,
  met de omvormer zo laat mogelijk (fase 5). Fase 1–4 zijn gebouwd (2026-10-12): het
  databaseschema is getest op martha (teruggedraaid), en op 2026-10-13 staat het live:
  prijzen, helpers en dashboard `/zonne-energie`. Fase 5 is voorbereid (2026-10-13): Grott met terugval is getest met een
  nagebootste datalogger, maar nog niet met de echte stick.
  Open: de contracttarieven, de gegevens van de installatie en het interval van de ShineLAN-X.
- **Warmtepomp** (2026-10-19): gebouwd en live, met de gegevens van de gebruiker (zie *CV-ketel
  tegen warmtepomp*). Open: een betrouwbaar gemeten warmteverlies (pas na een maand stookseizoen;
  tot die tijd geijkt op ~800 m³ per jaar) en het exacte jaarverbruik.
- **`check_config` geeft exit 0 bij een ongeldige template-optie** (gevonden op 2026-10-13,
  HA 2026.9.4). Hij logt alleen `ERROR:homeassistant.config:Invalid config for 'template' …`.
  `check()` in `martha_ha.py` kijkt alleen naar de exitcode en laat zo'n fout dus door. Na de
  herstart vangt de health-check het wel ("Invalid config" staat in `FATAL_LOG`), en komen de
  vorige bestanden terug. Te overwegen: `check()` laten afkeuren op `Invalid config` in de
  uitvoer.
- Offline OS-updates (zie hierboven).
- Back-up buiten martha (nu staan de back-ups op dezelfde schijf, zie C19).
- **De health-check mist fouten bij het opzetten van een platform.** "Error while setting up
  sql platform" (bij de eerdere gastabel) kwam niet door de health-check (gevonden op 2026-10-09). `FATAL_LOG` in
  `martha_ha.py` herkent het patroon niet. Het toevoegen moet nog worden afgewogen: een
  integratie die tijdelijk een apparaat mist, logt hetzelfde en zou dan worden teruggedraaid.
- LTSS is een community-integratie zonder onderhoudsgarantie (laatste release 2024-12).
  Terugvaloptie volgens ADR-001: `mqtt_statestream` → Telegraf → Timescale.
- **ADR-001 staat op martha** (verse installatie, 2026-10-07): schema toegepast, de Recorder
  schrijft in PostgreSQL en LTSS in `ltss`; `ltss_1m` en `ltss_1h` en hun policies bestaan.
  Met echte P1-data (2026-10-08) vult `ltss_1m` zich per minuut met gemiddelde, min, max en
  laatste waarde; `ltss_1h` is nog niet bekeken.
