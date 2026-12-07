ZOYI PLC / SLAC / ISO 15118 - 5 december 2026

Windows gebruiken
1. Open More (...) > PLC / SLAC / ISO 15118 (experimental).
2. Zonder auto: klik Demo session. Dit speelt een synthetische sessie af,
   herkenbaar aan SYNTHETIC DEMO. Er wordt niets naar de laadpaal gestuurd en
   de scope-instellingen blijven gelijk. Demo-waarden zijn geen metingen.
3. Kies het tabblad SLAC / ISO 15118. Elke regel heeft tijd, protocol,
   berichtnaam, richting, kwaliteit en samenvatting. Selecteer een regel voor
   alle velden en de oorspronkelijke bytes. De laatste 100 blijven zichtbaar;
   de selectie springt niet mee wanneer nieuwe berichten binnenkomen.
4. Open capture... leest een Ethernet-PCAP, PCAPNG of eerder opgeslagen
   protocol-events.jsonl. Het bronbestand blijft ongewijzigd. PCAPNG wordt
   ondersteund met Section, Interface en Enhanced Packet Blocks. Gebruik
   Ethernet-captures; andere linktypes worden expliciet gemeld.
5. Later met auto: verbind USB en sluit CP aan op CH1. Klik Start live PLC / HLC voordat je de auto aansluit of
   de laadpoging start. De app draagt de USB-verbinding exclusief over aan de
   ontvanger. Stop and restore herstelt de eerdere scope-instellingen.

Voor deze uitbreiding is geen nieuwe scopefirmware nodig bovenop CP-PWM2.
Laat de volledige plc_poc-map naast zoyi_gui.exe staan. Python moet op PATH
staan en de pakketten uit requirements.txt moeten geinstalleerd zijn.
De meegeleverde exi_codec/hlc_exi.exe werkt lokaal, zonder internetservice.

Wat wordt ontvangen
- Beacons: netwerk-ID, tijdelijke zenderidentificatie en beheerinformatie;
  volledige verificatie vereist header-CRC24 en payload-CRC32.
- HomePlug SOF: PHY-blokken worden gecontroleerd en samengevoegd tot een
  Ethernetframe. Alleen een compleet frame met geldige MAC-ICV bereikt de
  protocoldecoder. SACK en SOUND worden als controleheaders weergegeven.
- SLAC: CM_SLAC_PARM, CM_START_ATTEN_CHAR, CM_MNBC_SOUND, CM_ATTEN_CHAR,
  CM_SLAC_MATCH, CM_VALIDATE en de ondersteunde lokale sleutelmeldingen.
  Details bevatten onder andere RunID, adressen, aantal sounds, dempingen en
  matchinginformatie. Niet elk lokaal host/modembericht is op CP aanwezig.
- IPv6/SDP: adresontdekking, SECCDiscoveryReq/Res, endpoint, poort en TLS-keuze.
- TCP/V2GTP: gesegmenteerde berichten, duplicaten, hertransmissies en grenzen
  van applicatieberichten. Ontbrekende bytes worden niet verzonnen.
- SupportedAppProtocol, ISO 15118-2 en DIN SPEC 70121: echte EXI-decoding van
  de meegeleverde schema's. Alle velden blijven beschikbaar; de samenvatting
  toont onder andere respons, aangeboden/gevraagde stroom en spanning, SOC
  en laadstatus wanneer het ontvangen bericht die velden bevat.

Kwaliteit en beperkingen
- Decoded: het ontvangen bericht is op de betreffende laag ontcijferd.
  Dit betekent niet dat we de volledige laadsessie ontvangen hebben.
- Inferred: de applicatiestructuur is herkenbaar, maar onder andere de
  protocolonderhandeling of een deel van de TCP-stroom ontbreekt.
  Bij RF-opnamen kan ontvangst na een gat hervatten wanneer een nieuw segment
  precies begint met een volledig, geldig EXI-bericht. De ontbrekende data
  wordt weggegooid. Deze richting blijft Inferred tot een nieuwe verbinding;
  er wordt nooit over het gat heen een bericht samengesteld. PCAP-replay is
  standaard strikt en wacht op ontbrekende segmenten of een nieuwe verbinding.
- Partial / Header only: onvoldoende gegevens voor een volledig bericht,
  of een controleframe waarvan alleen de relevante header is gedecodeerd.
- Encrypted: versleutelde gegevens; geen verzonnen plaintext. HomePlug-data
  kan alleen worden ontsleuteld wanneer de juiste netwerksleutel beschikbaar
  komt uit een geldig ontvangen uitwisseling. Begin daarom vroeg te meten.
  Applicatie-TLS is een afzonderlijke encryptielaag en wordt niet ontsleuteld.
- Unsupported: herkende maar niet ondersteunde variant. ISO 15118-20,
  IPv6-fragmentreassemblage en gefragmenteerde HomePlug-MMEs zijn niet
  geimplementeerd; er worden geen willekeurige velden aan toegekend.

De scope maakt korte opnamen op CH1. De live-ontvanger vraagt 128 Ki samples
aan en gebruikt de twee ADC-kanalen samen voor de hogere samplefrequentie.
De werkelijke samplefrequentie en bufferlengte worden per opname bewaard.
Langere opnamen helpen bij langere SOF-berichten maar vergroten de overdrachtstijd.
De decoder verwerkt een gevonden burst per opname; meerdere bursts in dezelfde
opname worden niet allemaal onderzocht. Lange of gemiste berichten kunnen dus
ontbreken. Dit is een experimentele passieve ontvanger, geen volledige modem.

Bewaren
Live-opnamen: Documents/Zoyi PLC PoC captures/live_... (Windows kan Documents
naar OneDrive omleiden). De map bevat ruwe .frame/.f32 opnamen, metadata,
.beacon.json/.link.json decode-resultaten, events.jsonl en scope-instellingen.
Ook opnamen die niet direct gedecodeerd worden blijven bewaard.
De RF-tabel gebruikt de pc-ontvangsttijd, niet de exacte PLC-zendtijd.
Replay behoudt de oorspronkelijke pakkettijden uit het bestand.

Offline testen en bouwen
  python -m pip install -r plc_poc/requirements.txt
  python -m unittest discover -s plc_poc -p test_hlc_protocols.py
  python -m unittest discover -s plc_poc -p test_decode_link.py
  python -m unittest discover -s plc_poc -p test_hlc_pipeline.py
  python -m unittest discover -s plc_poc -p test_pcap_reader.py
  python -m unittest discover -s plc_poc -p test_live_session.py
  make -f tests/gui_capture_test.mk gui-capture-test -j2

De RF-tests gebruiken hpgp-emis-rx in de map naast de broncodemap, commit
bb808003ed110eb63ddc5a9695dd117604ff811f. EXI-helper bouwen en licenties:
zie exi_codec/README.txt en exi_codec/THIRD_PARTY.txt.
De uitgevoerde controles en hun grenzen staan in HLC-VALIDATION.txt.

Openbare uitleg
SLAC-berichtvolgorde: CharIN CCS Design Guide, pagina 38 (CP-start: pagina 57)
https://www.charin.global/media/pages/technology/ccs-specification/42a9d61e04-1626949173/design_guide_combined_charging_system_v7.pdf
Beacons: HomePlug Green PHY whitepaper, pagina 9-10
https://content.payda.krakow.pl/fileadmin/media/download/datasheets/powerline-communication/plc-homeplug-green-phy/homeplug_green_phy_whitepaper.pdf
Beaconstruktuur: HomePlug AV 1.1, sectie 4.4.3, gedrukte pagina 148
https://docbox.etsi.org/Reference/homeplug_av11/homeplug_av11_specification_final_public.pdf
EXI-codec: https://github.com/EVerest/libcbv2g

Gebufferde live-opname
Bij firmware met RAWBUF bewaart de scope één volledige CH1-opname van maximaal
131072 samples in RAM. De Windows-app zet de volgende trigger klaar vóór hij
de vorige opname via USB leest. De hoge en lage CP-plateaus blijven afwisselen.
De scope houdt de tweede opname vast tot de pc verder kan. Tijdens kopiëren,
het wisselen van trigger en kalibratie blijft er tijd tussen de opnamen.
Ook als beide buffers vol zijn kunnen er bursts verloren gaan.

Per opname bevat het JSON-bestand buffered, overlap_armed en transfer_s. De app
controleert volgnummer en samplegegevens vóór het decoderen. Bij Stop leest
hij de laatste gebufferde opname uit. Met oudere firmware of grotere opnamen
gebruikt de app de gewone overdracht. Voor een vergelijking vanaf de
opdrachtregel schakelt --no-buffer de overlap uit.

Automatische verwerking op de pc
Iedere opgeslagen opname komt in de wachtrij. De pc decodeert maximaal vier
opnamen tegelijk en verwerkt de resultaten in opnamevolgorde. Bij Stop and
restore geeft de app eerst de scope vrij. Finishing saved captures telt op
de pc af tot alle resultaten op schijf staan. Laat de app daarvoor open.
