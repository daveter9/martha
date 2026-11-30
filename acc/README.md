# Martha acc-omgeving

Acceptatieomgeving van martha in een Linux-sandbox met Docker (niet de WSL van de
gebruiker): dezelfde
Home Assistant + TimescaleDB-stack als op prod, ingericht met de scripts uit de repo zelf
(`install.sh --host-only`, `deploy.sh`, `setup_*.py`), met gesimuleerde apparaten.

| Container | Wat |
|---|---|
| `martha-acc` | Ubuntu 26.04 als "martha": draait de repo-scripts tegen de docker daemon van de sandbox. `/opt/homeassistant`, `/var/lib/martha` en `/etc/martha` zijn dezelfde paden als op de host, dus compose en `martha_ha.py` werken ongewijzigd. Geen systemd: `systemctl` is een no-op (back-uptimer en Grott draaien niet). |
| `homeassistant`, `timescaledb` | Het compose-project van prod (`host/docker-compose.yml`), zelfde versies als `offline/bundle.env`. |
| `martha-acc-sim` | P1-meter (DSMR 5 op `socket://127.0.0.1:2001`) en Growatt-omvormer (Modbus TCP op poort 502), met een dagritme, zon rond het middaguur en gas dat de thermostaat volgt. |
| `martha-acc-thermostat` | HomeKit-thermostaat (HAP-python, `Tstat-ACC001`, code `111-22-333`), dagprogramma 19,5 / 16 °C. |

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
- Historie begint bij het opzetten van de omgeving; er is geen prod-data.
