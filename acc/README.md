# Martha acc-omgeving

Acceptatieomgeving van martha in een Linux-sandbox met Docker (niet de WSL van de
gebruiker): dezelfde
Home Assistant + TimescaleDB-stack als op prod, ingericht met de scripts uit de repo zelf
(`install.sh --host-only`, `deploy.sh`, `setup_*.py`), met gesimuleerde apparaten.

| Container | Wat |
|---|---|
| `martha-acc` | Ubuntu 26.04 als "martha": draait de repo-scripts tegen de docker daemon van de sandbox. `/opt/homeassistant`, `/var/lib/martha` en `/etc/martha` zijn dezelfde paden als op de host, dus compose en `martha_ha.py` werken ongewijzigd. Geen systemd: `systemctl` is een no-op (back-uptimer en Grott draaien niet). |
| `homeassistant`, `timescaledb` | Het compose-project van prod (`host/docker-compose.yml`), zelfde versies als `offline/bundle.env`. |
| `martha-acc-sim` | P1-meter (DSMR 5 op `socket://127.0.0.1:2001`) en Growatt-omvormer (Modbus TCP op poort 502), aangestuurd door het huishoudmodel (`household.py`). |
| `martha-acc-thermostat` | HomeKit-thermostaat (HAP-python, `Tstat-ACC001`, code `111-22-333`); toont kamertemperatuur, setpoint en brander uit het huismodel. |

## Huishoudmodel en historie

`household.py` beschrijft het huis met de jaarcijfers van de gebruiker: **1.800 kWh stroom,
800 m³ gas, 3 kWp zonnepanelen op het zuiden** (schuin dak, 35°), koken op inductie, een
combiketel en een thermostaatprogramma van 19,5 / 15,5 °C.

- **Stroom:** dagverloop volgens standaardprofiel E1A (NEDU/MFFBAS 2026, november; werkdag,
  zaterdag, zondag), als basislast, koelkast, een vloeiend deel en apparaten erbovenop
  (waterkoker, inductie, oven, vaatwasser, wasmachine, droger). Dagtotaal = aandeel E1A van het
  jaarverbruik.
- **Gas:** verwarming uit een huismodel (warmteverlies, warmtecapaciteit, interne en
  zonnewinst) met het thermostaatprogramma, gekalibreerd op graaddagen (~575 m³/jaar,
  0,205 m³ per gewogen graaddag). Tapwater (~225 m³/jaar) per tapbeurt: douches van gemiddeld
  7,4 minuten (~0,24 m³) en korte tapbeurten, met voorrang op verwarming.
- **Zon:** echte instraling op het paneelvlak (Open-Meteo), performance ratio afgestemd op het
  PVGIS-gemiddelde voor november (~3,9 kWh/dag voor 3 kWp).
- **Weer:** het echte weer van de afgelopen weken en de verwachting voor nu (Open-Meteo).

Elke dag heeft een eigen plan (douches, apparaten), geseed op de datum, zodat historie en live
hetzelfde gedrag tonen. `history.py` (eenmalig via `up.sh`) vult de periode vanaf de start
van de zonnepanelen (`input_datetime.solar_start`) tot de eerste live meting: ruwe states in
LTSS zoals HA ze geschreven zou hebben, `ltss_1m`/`ltss_1h` ververst, ontbrekende
day-ahead-prijzen (EnergyZero), HA-statistieken voor de grafieken, en `solar_1m`/`heat_1m`
opnieuw berekend met de eigen setup-scripts. Opnieuw draaien vervangt de vorige historie:

```bash
docker exec martha-acc python3 /repo/acc/history.py
```

## Gebruik

Vanuit `acc/`, op een Linux-host met Docker (rootless-gebruiker in de groep `docker` volstaat):

```bash
./up.sh       # opzetten of repareren (idempotent)
./deploy.sh   # host/ van deze checkout (huidige branch, ook ongecommit) naar acc,
              # setup-scripts gekozen uit de diff zoals deploy.ps1
./deploy.sh setup_heat dashboards   # of expliciet
docker exec martha-acc cat /etc/martha/acc-login.json   # inlog HA
```

## Verschillen met prod

- Images en LTSS-wheels komen van internet (prod: offline bundle).
- HA vertrouwt de lokale reverse proxy (de preview-tunnel): `use_x_forwarded_for` en
  `trusted_proxies` 127.0.0.1/::1 in `.storage/http`.
- De sandbox-firewall laat mDNS (UDP 5353) door (`open-mdns.sh`; opnieuw na een herstart van de VM).
- Geen prod-data: de historie is gesimuleerd (zie hierboven), met echt weer en echte prijzen.
