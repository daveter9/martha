# Werkafspraken voor Claude

- **Vastleggen in de repo.** Afspraken, voorkeuren en beslissingen gaan in deze repo,
  niet in een lokaal geheugen: werkafspraken in dit bestand, design constraints en
  architectuurbeslissingen in [DESIGN.md](DESIGN.md). Nieuwe constraints die je
  tegenkomt neem je daar meteen op.
- **Commits.** Conventional commits, logisch opgesplitst. Push na elke commit meteen.
  Kijk vóór elke push (`git log origin/master..HEAD`) of er lokaal nieuwe commits zijn
  bijgekomen die niet van jou zijn; meld die eerst, in plaats van ze ongezien mee te pushen.
- **Meteen naar productie.** Na elke aanpassing zet je die direct op martha (prod), niet
  alleen in de repo: committen, pushen en dan `deploy.ps1` (zie *Back-ups en deploy* in
  DESIGN.md). Dat maakt eerst een config-back-up met de commit (C19), kopieert `host/` met
  `scp`, draait `install.sh --host-only` en de setup-scripts die bij de diff horen, en zet bij
  een fout de config terug. Over `ssh david@martha.local` (key-login). sudo vraagt een
  wachtwoord; dat komt nooit in de repo.
  Draait Claude op martha zelf (clone in `/home/david/martha`), dan deployt die met
  `deploy-local.sh`, met het sudo-wachtwoord uit de sessie op stdin.
  Pushen kan daar ook (deploy key met schrijfrecht voor alleen deze repo; keuze van de gebruiker,
  2026-12-28). **Nooit force-pushen**: GitHub blokkeert dat, en dat blijft zo.
- **Taal.** Overleg en documentatie in het Nederlands; code en commentaar in scripts in het Engels.
  Ook als de gebruiker in het Engels schrijft, antwoord je in het Nederlands.
- **Kort antwoorden.** Antwoord zo kort mogelijk, liefst in 2 of 3 zinnen: vooral een
  samenvatting en een conclusie. Wil de gebruiker details, dan vraagt hij wel door.
- **Architectuurvragen** stel je aan de gebruiker, in plaats van zelf te kiezen.
- **Vragen stel je in de sessie, één tegelijk.** Stelt de gebruiker een
  aanpassing voor, dan bouw je die meteen, zonder eerst om bevestiging te vragen.
  Overleggen over een plan of strategie is nog geen opdracht om te bouwen: leg het vast en
  wacht tot de gebruiker zegt dat het gebouwd mag worden.
- **Alleen analyseren is alleen lezen.** Vraagt de gebruiker om iets te bekijken, te volgen of uit
  te zoeken, dan verander je geen instellingen; meld wat je vindt en stel een oplossing voor.
- **Zeg wat je weet en wat je denkt.** Maak onderscheid tussen gemeten of nagekeken en vermoed, en
  zeg erbij wat niet getest is.
- **Alleen wat gevraagd is.** Voeg in HA niets toe waar de gebruiker niet om vroeg (C24 in
  DESIGN.md); stel extra's voor in plaats van ze te bouwen.
- **Privacy: de repo is publiek.** Geen namen van gezinsleden (ook niet als kamernaam),
  accountnamen, e-mailadressen, serienummers, wachtwoorden, sleutels of tokens in bestanden of
  commitberichten. Handleidingen en foto's komen er ook niet in. De Zigbee-netwerksleutel komt
  nergens in logs of uitvoer. Het e-mailadres van de auteur komt alleen uit de git-config.
- **iCloud: nooit automatisch verwijderen.** Foto's uit iCloud halen doet alleen de gebruiker zelf,
  met een apart commando (zie *Back-upstrategie voor de foto's* in DESIGN.md).
- **Niet testen in WSL.** Gebruik de WSL-distro's van de gebruiker niet om iets te
  testen, ook niet read-only of als simulatie. Verifieer met wat native op Windows
  draait (PowerShell, `bash -n` in Git Bash). Vraag het eerst als je een andere
  Linux-omgeving wilt gebruiken.
- **Offline installeren is een harde eis.** Installeren en updaten op de doel-pc mag geen
  netwerk nodig hebben. Home Assistant mag in gebruik wel internet gebruiken, maar moet
  ook zonder internet werken (zie C1 en C1a in DESIGN.md).
