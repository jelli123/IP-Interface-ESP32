# Selfbus KNXnet/IP Interface (ESP32)

KNXnet/IP-Interface aus einem ESP32 und einem **Selfbus SB-Interface
(LPC1115)**, das die [TP-UART-2-Emulation](../TPUART2-Emu) ausführt.

Konzeptionell an [ip4knx](https://github.com/tostmann/ip4knx) orientiert, aber
neu geschrieben und modularisiert. ip4knx zielt auf die Busware-TUL-Sticks mit
NCN5130-Transceiver; hier sitzt stattdessen ein Selfbus-Interface am UART.

```
   KNX TP1  ──  SB-Interface (LPC1115)  ──UART 19200 8E1──  ESP32  ──WLAN──  ETS / HA / knxd
                TP-UART-2-Emulation                        KNXnet/IP
```

---

## Funktionsumfang

| | |
|---|---|
| KNXnet/IP Routing | Multicast, Auto-Discovery in Home Assistant |
| KNXnet/IP Tunneling | 10 gleichzeitige Verbindungen (ETS, HA, Node-RED …) |
| **KNX-Zeitserver** | DPT 19.001 / 10.001 / 11.001, NTP + optionaler RV-3028-C7 || **Ethernet (optional)** | W5500 über SPI, beim Start automatisch erkannt || Web-Dashboard | Status, Buslast, Telegrammzähler, Systeminfo |
| WLAN-Einrichtung | Captive Portal (offener AP), Improv über USB **oder** schon beim Flashen mitgegeben |
| Programmiermodus | per Klick im Dashboard, kein Tastendruck am Gerät nötig |
| **ETS-Zugriff** | pro Weg sperrbar (TP, Tunnel, Routing), Freigabe auf Zeit per Taster |
| **KNX Secure** | KNXnet/IP Secure (Tunnel, Device Management, Routing) und Data Secure für das Management, siehe [unten](#knx-secure) |
| KNXnet/IP über TCP | Core v2, wie die ETS 6 Tunnel und Secure Sessions aufbaut; abschaltbar |
| KNXnet/IP v2 | Tunnelling v2 (Feature-Dienste), Device Management v2 (cEMI-Transportschicht), Routing mit IP System Broadcast |
| **Geräteidentität** | im Dashboard einstellbar oder aus einer knxprod eingelesen, mit Prüfung der Ladeprozedur |
| OTA-Update | Datei-Upload **und** Online-Pull aus einem Manifest |
| Signierte Updates | online nur mit gültiger Signatur, beim Upload mit Rückfrage |
| **LPC-Programmierung** | SB-Interface über zwei GPIO erkennen und flashen |
| Anti-Brick | zwei App-Partitionen + Bootloader-Rollback |
| WLAN-Watchdog | erkennt stille Abbrüche und verlorene DHCP-Leases |
| TP-Link-Watchdog | erneuert den Reset-Handshake, wenn das SB-Interface stumm wird |
| Auslastung | TP1-Buslast, Kern-0-Last und Hauptschleifen-Last, mit Spitzenwertmarker |
| Betriebsstunden | zählen über Neustarts und Stromausfälle hinweg weiter |
| Lagermodus | die RTC entlädt ihren Puffer nicht, solange das Gerät ohne Strom lagert |
| Busmonitor | Telegramme beider Seiten im PSRAM, mit Filter und Trigger |
| SD-Karte (optional) | über SPI, im Betrieb steckbar; bisher nur Erkennung und Anzeige |
| HTTPS | Dashboard und API nur verschlüsselt, mit selbst erzeugtem oder eigenem Zertifikat |
| mDNS | `https://sbip.local` |
| CSRF-Schutz | Origin-Prüfung auf allen schreibenden Endpunkten |
| Sperre für öffentliche Adressen | wer mit einer öffentlichen IP-Adresse kommt, wird abgewiesen; abschaltbar |

---

## Unterstützte Hardware

Der **ESP32-S3 mit PSRAM und mindestens 8 MB Flash**, etwa ein Modul N8R8 oder
N16R8. Umgebung: `esp32s3`.

Andere Varianten gehen nicht mehr, seit Dashboard und API über HTTPS laufen:

| Grenze | Warum |
|---|---|
| ab 8 MB Flash | Das Image ist rund 2 MB groß und passte gerade noch in einen Slot des alten 4-MB-Layouts. Für alles Weitere war dort kein Platz. |
| PSRAM | Jede HTTPS-Verbindung braucht rund 40 KB, ein Browser öffnet bis zu sechs zugleich. Im internen RAM wären es zwei. |

ESP32 (WROOM/WROVER), S2, C3 und C6 sind deshalb aus der
[platformio.ini](platformio.ini) entfallen. Die letzte Firmware für sie ist
die vor dieser Änderung.

**Anforderungen:** ein freier Hardware-UART für KNX, getrennt vom Debug- und
USB-Port.

**Zu den zwei Kernen:** Netzwerk, Webserver und die Verschlüsselung laufen auf
Kern 0, `loop()` mit dem KNX-Stack auf Kern 1. Das zeitkritische TP1-Bit-Timing
und die ACK-Erzeugung übernimmt ohnehin das SB-Interface – genau der Vorteil
dieser Architektur gegenüber einem direkt angebundenen Transceiver. Der ESP32
sieht nur noch einen Bytestrom mit 19200 Baud, ab Emulator 0.11 mit 115200 Baud.

---

## Hardware

### Verdrahtung

| SB-Interface (LPC1115) | ESP32 |
| --- | --- |
| `PIN_TX` (PIO1_7) | RX (`SBIP_KNX_RX_PIN`) |
| `PIN_RX` (PIO1_6) | TX (`SBIP_KNX_TX_PIN`) |
| `/RESET` (PIO0_0) | `SBIP_LPC_RESET_PIN`, optional |
| `PIO0_1` | `SBIP_LPC_ISP_PIN`, optional |
| `/LPC_READY` (PIO2_6) | `SBIP_LPC_READY_PIN`, optional |
| GND | GND |

Beide Seiten 3,3 V TTL, kein Pegelwandler. **19200 Baud, 8E1.**

Ab Emulator 0.11 schaltet die Firmware die Verbindung bei jeder Erkennung des
SB-Interface auf **115200 Baud ohne Drosselung** um (`U_EmuConfigure`, siehe
[TPUART2-Emu](../TPUART2-Emu/README.md)). Bei 19200 Baud lag ein
Datentelegramm 26 ms auf der UART, bevor es auf den Bus ging. Das war rund ein
Drittel jedes Zyklus aus Anfrage und Antwort, etwa beim Selfbus Updater.
`-DSBIP_TP_RATE=0` lässt es bei 19200 Baud.

Fällt der Emulator auf 19200 Baud zurück, weil der LPC neu gestartet ist oder
5 s lang keine Anfrage kam, verliert der Stack die Verbindung. Spätestens
nach 15 s fragt die Firmware das SB-Interface dann neu ab und handelt die Rate
neu aus. Im Log steht dazu „TP link down“ und „TP: asking the SB-Interface
again, was at 115200 baud“.

`/RESET` und `PIO0_1` sind nur für das Programmieren des LPC nötig, siehe
*SB-Interface programmieren*. Ohne sie läuft alles andere unverändert.

**`/LPC_READY`** (ab Emulator 0.12) ist low-aktiv: low, solange der Emulator
läuft und der STKNX Busspannung meldet (`KNX_OK` und `VCC_OK`). Im Reset, im
ISP und beim Booten hält der Pull-up des LPC die Leitung high, die Firmware
schaltet ihren eigenen Pull-up dazu. **Keinen Pull-down bestücken** – er
kämpft gegen den Pull-up des LPC und ergibt keinen gültigen Pegel. Mit der
Leitung

* zeigt das Dashboard die **Busspannung**, und „Verbindung“ sowie der
  Verbindungsstatus an die Tunnel (Feature 0x03) gehen sofort auf „getrennt“,
  wenn sie fehlt – ohne die Leitung erst gar nicht, weil der Emulator weiter
  antwortet;
* stellt die Firmware die Verbindung sofort neu her, wenn die Leitung wieder
  aktiv wird, statt bis zu 15 s auf den Timeout zu warten. Ein neu
  gestarteter LPC und eine zurückgekehrte Busspannung sehen gleich aus, die
  Firmware behandelt beide wie einen Neustart.

Ausgewertet wird sie nur, wenn `U_EmuIdentify` meldet, dass der Emulator sie
treibt; eine ältere Firmware lässt den Pin offen. Auf dem ESP32-S3-DevKitC
liegt sie auf GPIO 6, direkt neben den beiden ISP-Leitungen. Im
Hardware-Profil heißt das Feld `lpc_ready`, `-1` schaltet sie ab.

Die Stromversorgung des ESP32 sollte **nicht** aus dem SB-Interface kommen. Das
KNX-Busnetzteil des Selfbus-Interfaces ist für die WLAN-Stromspitzen (bis
~350 mA beim RF-Init) nicht ausgelegt. ip4knx umgeht das auf der bus-powered
TULX32 mit deaktiviertem Brownout-Detector, reduziertem CPU-Takt und 1,5 s
Kondensator-Ladezeit – diese Krücken sind hier bewusst nicht übernommen.

### Pin-Belegung

| Env | Board | KNX-UART | RX / TX | LED | Taster |
| --- | --- | --- | --- | --- | --- |
| `esp32s3` | ESP32-S3-DevKitC | UART1 | 18 / 17 | 48 (SK6812) | 0 |

Auf dem **S3-DevKitC** gibt es keine einfache LED, sondern eine
**SK68/WS2812-RGB-LED**. Die braucht ein getaktetes serielles Protokoll;
`digitalWrite()` bleibt dort ohne sichtbare Wirkung. Das Profil des S3 legt
sie deshalb als adressierbare LED an, siehe *Taster und LEDs*.

> **Vorsicht beim S3-DevKitC-1: der LED-Pin hängt an der Board-Revision.**
> **v1.0 treibt sie über GPIO 48, v1.1 über GPIO 38** – beide Versionen sind
> im Handel, und Espressif nennt genau das als einzigen Unterschied. Der
> Arduino-Variantenheader kennt nur GPIO 48, weshalb auch `rgbLedWrite()` auf
> v1.1-Boards wirkungslos bleibt. Die Vorgabe hier ist 48; bleibt die LED
> dunkel, im Dashboard auf 38 umstellen – ohne Neubau.

I2C für die optionale RTC: 8/9. SPI für den optionalen W5500: 12/13/11, CS 10,
siehe *Ethernet*. SPI für die optionale SD-Karte: 48/15/47, CS 16, siehe
*SD-Karte*.

Anpassung über die `-DSBIP_*`-Flags in [platformio.ini](platformio.ini).

> **Wichtig:** Diese Flags sind nur noch **Vorgabewerte**. Was das Gerät
> tatsächlich verwendet, steht in NVS und ist über das Dashboard änderbar –
> siehe *Hardware-Profil*. Ein Image läuft damit auf mehreren Boards.

---

## Hardware-Profil

Pinbelegung, UART-Nummer und Bestückungsoptionen sind zur Laufzeit
konfigurierbar. Das Dashboard bietet ein Formular, JSON-Upload und -Download.

### Was konfigurierbar ist

| Feld | Bedeutung |
| --- | --- |
| `knx_uart`, `knx_rx`, `knx_tx` | KNX-Anbindung zum SB-Interface |
| `lpc_ready` | `/LPC_READY` vom SB-Interface, siehe *Verdrahtung* |
| `lpc_reset`, `lpc_isp`, `lpc_invert` | Steuerleitungen zum LPC, siehe *SB-Interface programmieren* |
| `buttons[]`, `leds[]` | vorhandene Taster und LEDs, siehe *Taster und LEDs* |
| `button_assign[]`, `led_assign[]` | wozu sie dienen |
| `i2c_enabled`, `i2c_sda`, `i2c_scl` | RV-3028-C7 |
| `rtc_charge_ohms` | Ladewiderstand im RV-3028 für dessen Puffer, `0` = nicht laden |
| `fram_fitted` | FRAM ohne Device-ID an I2C 0x50 für die Folgenummern des Security Proxys; ein Fujitsu MB85RC wird ohne erkannt. Nie ein EEPROM |
| `eth_enabled`, `eth_sck`, `eth_miso`, `eth_mosi`, `eth_cs`, `eth_irq`, `eth_rst`, `eth_spi_mhz` | W5500 |
| `sd_enabled`, `sd_sck`, `sd_miso`, `sd_mosi`, `sd_cs`, `sd_spi_mhz` | SD-Karte, siehe *SD-Karte* |
| `log_kib`, `monitor_kib` | PSRAM für Protokoll und Busmonitor, siehe *PSRAM aufteilen* |

`-1` bedeutet bei den Peripherie-Pins „nicht bestückt". Ein hochgeladenes JSON
darf Teilmengen enthalten – fehlende Felder behalten ihren Wert. Eine
**angegebene Liste ersetzt** die bisherige vollständig; nur so lässt sich die
letzte Zeile überhaupt löschen.

Beispiel:

```json
{
  "knx_uart": 1,
  "knx_rx": 18,
  "knx_tx": 17,
  "lpc_reset": 4,
  "lpc_isp": 5,
  "lpc_invert": false,
  "lpc_ready": 6,
  "buttons": [
    { "name": "prog",  "pin": 0, "trigger": 0 },
    { "name": "setup", "pin": 0, "trigger": 1 }
  ],
  "leds": [
    { "name": "rgb", "pin": 48, "kind": 1, "rgb_type": 1, "rgb_index": 0 }
  ],
  "button_assign": [
    { "target": "prog",  "function": 0 },
    { "target": "setup", "function": 2 }
  ],
  "led_assign": [
    { "target": "rgb", "condition": 0, "colour": 0, "pattern": 1 },
    { "target": "rgb", "condition": 3, "colour": 1, "pattern": 0 },
    { "target": "rgb", "condition": 5, "colour": 6, "pattern": 4 }
  ],
  "i2c_enabled": true,
  "i2c_sda": 8,
  "i2c_scl": 9,
  "rtc_charge_ohms": 3000,
  "eth_enabled": true,
  "eth_sck": 12, "eth_miso": 13, "eth_mosi": 11, "eth_cs": 10,
  "eth_irq": -1, "eth_rst": -1, "eth_spi_mhz": 20,
  "sd_enabled": false
}
```

---

## Taster und LEDs

Beide sind Listen mit höchstens **acht** Zeilen. Jede Zeile trägt einen Namen,
über den eine zweite Liste ihr eine Funktion zuordnet. Die Zuordnung geht über
den **Namen**, nicht über die Zeilennummer – Umsortieren im Dashboard kann
deshalb nicht versehentlich auf andere Hardware zeigen.

Namen dürfen 1 bis 16 Zeichen aus `A-Z a-z 0-9 _ -` enthalten. Die Beschränkung
ist nicht kosmetisch: Namen landen in JSON und im Dashboard, und ein
Anführungszeichen an der falschen Stelle wäre dort ein Loch.

### Taster

| Feld | Werte |
| --- | --- |
| `name` | 1–16 Zeichen |
| `pin` | GPIO, muss als Eingang taugen |
| `trigger` | `0` kurz, `1` lang, `2` sehr lang |

Kurz ist ein Druck zwischen 40 ms und einer Sekunde und wird beim **Loslassen**
ausgewertet. Lang ab 2 s, sehr lang ab 6 s – beide feuern, **während** der
Taster noch gehalten wird. Das ist Absicht: Wer Werkeinstellungen auslöst,
soll es merken, bevor er loslässt.

Derselbe GPIO darf mehrfach vorkommen, solange sich die Auslösung
unterscheidet. Genau so ist die Vorgabe gebaut – ein Taster, kurz für den
Programmiermodus, lang für die WLAN-Einrichtung.

**Funktionen** (`function` in `button_assign`):

| Wert | Funktion | Wirkung |
| --- | --- | --- |
| 0 | Programmiermodus | schaltet den KNX-Programmiermodus um |
| 1 | Werkeinstellungen | löscht **die gesamte** NVS-Partition und startet neu |
| 2 | WLAN Grundeinstellung | öffnet den Provisioning-Accesspoint |
| 3 | Gerät neu starten | Neustart |
| 4 | WLAN ein/aus | schaltet das Funkmodul um, wirkt nach dem Neustart |
| 5 | ETS-Zugriff 15 min freigeben | öffnet alle Wege auf Zeit, ein zweiter Druck beendet das |
| 6 | ETS-Zugriff über TP sperren/freigeben | schaltet den Weg über die TP-Linie um |
| 7 | ETS-Zugriff über LAN/WLAN sperren/freigeben | Tunnel und Routing zusammen |
| 8 | ETS-Zugriff ganz sperren/freigeben | alle Wege |

> **Vorsicht bei 1.** Werkeinstellungen löscht auch die WLAN-Zugangsdaten und
> das Hardware-Profil. Das braucht physischen Zugang, was die Absicherung ist.

5 bis 8 sind Vorlagen für *ETS-Zugriff pro Weg sperren*, siehe dort. 6 bis 8
ändern die gespeicherte Einstellung. Nach dem Sperren stellen 7 und 8 beim
nächsten Druck wieder her, was vorher offen war – wer nur den Tunnel
freigegeben hatte, bekommt nicht plötzlich auch das Routing.

**WLAN abschalten geht nur mit Ethernet-Hardware.** Voraussetzung ist, dass
der W5500 beim Start geantwortet hat – ein Kabel oder eine IP-Adresse ist
**nicht** nötig. Ein gesteckter, aber nicht verbundener Chip lässt einen Weg
zurück offen; gar kein Chip nicht.

Das wird an zwei Stellen geprüft: Der Taster verweigert das Abschalten, und
`NetManager::begin()` schaltet das Funkmodul beim Start wieder ein, wenn kein
W5500 antwortet. Damit sperrt auch ein ausgebautes Ethernet-Board niemanden
aus – das Gerät kommt beim nächsten Start von selbst mit WLAN hoch.

### LEDs

| Feld | Werte |
| --- | --- |
| `name` | 1–16 Zeichen |
| `pin` | GPIO, muss als Ausgang taugen |
| `kind` | `0` einfache LED, `1` adressierbare LED |
| `active_low` | nur bei `kind` 0 |
| `rgb_type` | nur bei `kind` 1: `0` WS2812, `1` SK6812 |
| `rgb_index` | nur bei `kind` 1: Position in der Kette, 0–63 |

> Im Dashboard wird die Position **ab 1** angezeigt – „die erste LED ist die
> 1" ist die natürlichere Zählung. Im JSON bleibt sie **ab 0**, weil sie dort
> ein Feldindex ist. Die Oberfläche rechnet um.

Eine adressierbare LED ist **eine Position in einer Kette**. Zeilen mit
demselben GPIO beschreiben dieselbe physische Leitung: Sie müssen denselben
`rgb_type` und verschiedene `rgb_index` haben. Die Kettenlänge ergibt sich aus
dem größten verwendeten Index – es gibt kein separates Anzahlfeld.

WS2812 und SK6812 sind weitgehend austauschbar: beide erwarten drei Bytes in
der Reihenfolge Grün, Rot, Blau bei 1,25 µs pro Bit. Unterschiedlich sind nur
die High-Zeiten (WS2812 0,4/0,8 µs, SK6812 0,3/0,6 µs). Falsch gewählt läuft es
meist trotzdem, nur mit weniger Reserve.

**Funktionen** (`function` in `led_assign`):

**Zuordnung** (`led_assign`): Jede Zeile verbindet eine LED mit **einem
Zustand**, einer Farbe und einem Muster. Dieselbe LED darf beliebig oft
vorkommen – genau darum geht es.

| Feld | Werte |
| --- | --- |
| `target` | Name aus `leds` |
| `condition` | `0` Programmiermodus aktiv, `1` AP-Modus offen, `2` keine TP-Verbindung, `3` online, `4` offline, `5` Heartbeat, `6` GA-Filter deaktiviert, `7` ETS-Zugriff auf Zeit offen, `8` ETS-Zugriff über TP offen, `9` ETS-Zugriff über LAN/WLAN offen, `10` ETS-Zugriff ganz gesperrt, `11` Flash-Vorgang läuft |
| `colour` | `0` rot, `1` grün, `2` blau, `3` gelb, `4` cyan, `5` magenta, `6` weiß, `7` orange |
| `pattern` | `0` Dauerlicht, `1` langsam blinken (1 Hz), `2` schnell blinken (5 Hz), `3` Doppelblitz, `4` kurzer Blitz alle 2 s |

**Die Reihenfolge ist die Rangfolge.** Pro LED gilt die oberste Zeile, deren
Zustand gerade zutrifft; alles darunter ist für diese LED verdeckt. Im
Dashboard verschieben ↑ und ↓ die markierte Zeile. Damit zeigt eine
**einzelne** LED nacheinander alles, was gerade wichtig ist – der
Programmiermodus verdeckt den Netzzustand, dieser den Herzschlag.

Die Vorgabe legt genau das an:

| # | Zustand | Farbe | Muster |
| --- | --- | --- | --- |
| 1 | Flash-Vorgang läuft | magenta | schnell blinken |
| 2 | Programmiermodus aktiv | rot | langsam blinken |
| 3 | AP-Modus offen | blau | Doppelblitz |
| 4 | keine TP-Verbindung | gelb | schnell blinken |
| 5 | online | grün | Dauerlicht |
| 6 | Herzschlag | weiß | kurzer Blitz |

**Flash-Vorgang läuft** gilt, solange eine Firmware geschrieben wird: die des
Geräts, hochgeladen oder als Online-Update, und die des SB-Interface. Die
Zeile gehört über „keine TP-Verbindung“, denn während der LPC beschrieben
wird, fehlt auch die. Ein vor dieser Version gespeichertes Profil enthält sie
nicht, dort im Dashboard ergänzen.

Höchstens **zwölf** Zeilen. Derselbe Zustand zweimal auf derselben LED wird
abgelehnt – die untere Zeile wäre unerreichbar.

Die **Farbe** wirkt nur bei adressierbaren LEDs; eine einfache LED
unterscheidet die Zustände allein am Muster. Statt eines freien Farbwerts gibt
es eine feste Palette: Die Helligkeit muss ohnehin gedeckelt werden, und mehr
als eine Handvoll klar unterscheidbarer Farben kann eine 5-mm-Anzeige nicht
transportieren.

Der **Herzschlag** ist der einzige Zustand mit einem Schalter auf der
Startseite; er ist standardmäßig **aus**. Wie er aussieht, steht trotzdem im
Profil.

### Änderungen brauchen einen Neustart – meistens

Peripherie lässt sich nicht verschieben, während sie läuft. Pins, Chiptypen
und Kettenpositionen werden deshalb **genau einmal** beim Start gelesen; das
Dashboard bietet nach dem Speichern einen Neustart an.

Ändert sich nur die **Zuordnung**, wirkt das sofort. Welchen Zustand eine LED
anzeigt und was ein Taster auslöst, wird bei jedem Durchlauf frisch
nachgeschlagen – eine andere Farbe kostet also keinen Neustart. Ob das
zutrifft, entscheidet `HwConfig::sameWiring()`; die Antwort steht als
`reboot_required` in der Antwort auf den POST.

### Warum das Gerät dabei nicht unbrauchbar wird

Eine falsche Pin-Angabe kann das Gerät im Prinzip lahmlegen – etwa ein Pin am
SPI-Flash. Drei unabhängige Sicherungen verhindern das:

**1. Prüfung vor dem Speichern.** [src/hw_config.cpp](src/hw_config.cpp) lehnt
ab:

* GPIOs, die es auf diesem Chip nicht gibt (`GPIO_IS_VALID_GPIO`)
* Eingangs-only-Pins dort, wo ein Ausgang nötig ist (`GPIO_IS_VALID_OUTPUT_GPIO`)
* **Pins am SPI-Flash** – chipabhängig: ESP32 6–11, S2/S3 26–32, C3 11–17,
  C6 24–30. Diese liegen *innerhalb* der gültigen GPIO-Maske, werden also von
  den ESP-IDF-Makros nicht erfasst; ein Zugriff killt die laufende Firmware
  sofort. Deshalb explizit geprüft.
* doppelt belegte Pins – immer ein Fehler, und ein besonders unangenehmer:
  Zwei Peripherien am selben Pin erzeugen Symptome weit weg von der Ursache.
  Ausgenommen sind zwei Fälle, in denen die Doppelung Absicht ist: mehrere
  Tasterzeilen mit **verschiedener Auslösung** und mehrere LED-Zeilen auf
  **derselben Kette**.
* Namen außerhalb `A-Z a-z 0-9 _ -` oder länger als 16 Zeichen, doppelte
  Namen, zu viele Zeilen (acht je Liste, zwölf bei der LED-Zuordnung)
* Zuordnungen auf unbekannte Namen, unbekannte Funktions-, Zustands-, Farb-
  oder Musternummern, mehrere Funktionen für denselben Taster und derselbe
  Zustand zweimal auf derselben LED
* LED-Zeilen auf einer Kette mit unterschiedlichem Chiptyp oder gleicher
  Position
* UART-Nummern außerhalb `0 … SOC_UART_NUM-1`

**2. Crash-Loop-Erkennung.** Ein neu gespeichertes Profil gilt als
*unbewährt*. Jeder Start zählt einen NVS-Zähler hoch; nach 20 s Laufzeit setzt
`HwConfig::loop()` ihn zurück. Startet das Gerät zweimal nicht bis dahin
durch, wird das Profil verworfen und die Image-Werte greifen. Dasselbe Muster
wie beim OTA-Rollback.

**3. Werkeinstellungen zur Laufzeit.** Zwei Wege, beide löschen die gesamte
NVS-Partition:

* *System → Werkeinstellungen* im Dashboard (`POST /api/factory`), mit
  doppelter Rückfrage.
* Ein Taster mit dieser Funktion, siehe *Taster und LEDs*.

Der Knopf im Dashboard ist der wichtigere von beiden: Die Vorgabe enthält
**keinen** Werkeinstellungs-Taster, und ohne einen solchen blieb sonst nur das
Löschen des Flash über USB – ein schlechter Rettungsweg für ein Gerät, das im
Verteiler sitzt und über das Netz erreichbar ist.

Gelöscht wird in beiden Fällen im Haupttask, nicht im Web-Handler:
`nvs_flash_erase()` entzieht jedem offenen `Preferences`-Handle die Grundlage,
also darf danach nichts mehr auf dem alten Inhalt weiterlaufen.

> *Profil im Gerät löschen* im Profildialog ist etwas anderes und viel
> harmloser: Es leert nur den Namensraum `hwcfg`, WLAN und KNX bleiben. Es
> meldet jetzt auch, wenn das misslingt, statt einen Erfolg zu behaupten.

> **Warum es keine Taster-Rettung beim Einschalten gibt.** Naheliegend wäre,
> den Taster während des Starts gedrückt zu halten. Das kann auf keinem
> ESP32 funktionieren: Der Taster, den jedes DevKit hat, ist der
> **Boot-Strapping-Pin** – GPIO 0 bei ESP32, S2 und S3, **GPIO 9** bei C3 und
> C6. Der wird beim Verlassen des Resets abgetastet; liegt er auf Masse, geht
> der ROM in den seriellen Download-Modus und die Anwendung startet gar nicht
> erst. Der Rettungsweg wäre also genau dann tot, wenn man ihn braucht.
> Deshalb erledigen das die Crash-Loop-Erkennung und der Laufzeit-Taster.

Auf S3-Modulen mit **Octal**-Flash/PSRAM sind zusätzlich GPIO 35–37 belegt.
Bei aktiviertem PSRAM (`memory_type = qio_opi`, siehe unten) erkennt die
Validierung das über `CONFIG_SPIRAM_MODE_OCT` und weist diese Pins ab.

---

## SB-Interface programmieren

Der LPC1115 des SB-Interface trägt einen **ROM-Bootlader**, der ein
zeilenweises ASCII-Protokoll über UART0 spricht (NXP UM10398, Kapitel 26).
Genau die UART, an der ohnehin der KNX-Stack hängt. Zwei zusätzliche
Steuerleitungen genügen daher, um den LPC ohne Debug-Adapter zu erkennen, zu
löschen und neu zu programmieren.

### Welche GPIO

Vorgeschlagen und in [platformio.ini](platformio.ini) für den S3 eingetragen:

| Signal | GPIO | LPC-Pin |
| --- | --- | --- |
| `lpc_reset` | **4** | `/RESET` (PIO0_0) |
| `lpc_isp` | **5** | `PIO0_1` |

Auf dem S3-DevKitC-1 bleiben nach KNX-UART, I2C, SPI, Taster und RGB-LED nur
wenige Pins ohne Zweitaufgabe übrig. GPIO 4 und 5 sind zwei davon: kein
Strapping-Pin, nicht Flash oder PSRAM (26–37), nicht USB (19/20), nicht JTAG
(39–42), nicht UART0 (43/44) und nicht die RGB-LED (38/48). Sie liegen
nebeneinander und direkt neben dem I2C-Paar, was die Verdrahtung kurz hält.

Beide sind für andere Boards frei wählbar; die Validierung des Profils prüft
sie wie jeden anderen Pin.

### Ruhezustand heißt loslassen

Die Leitungen werden **open drain** betrieben: Zum Auslösen zieht der ESP32
sie auf Masse, sonst schaltet er den Pin auf Eingang. `/RESET` und `PIO0_1`
haben Pull-ups am LPC, also bleibt der LPC in seinem Anwendungsprogramm,
solange der ESP32 nichts tut.

Das ist keine Kosmetik. Ein ESP32 kommt mit hochohmigen Eingängen aus dem
Reset, und bis `hwConfig.begin()` gelaufen ist, ist jeder Pin unbestimmt.
Würde der Ruhezustand ein getriebener Pegel sein, hinge der LPC während des
gesamten ESP32-Starts in einem undefinierten Zustand – im ungünstigen Fall im
Reset.

Für Platinen mit **Invertern** in beiden Leitungen – etwa der vorhandene
Raspberry-Pi-Aufsatz – gibt es `lpc_invert`. Dann wird in beide Richtungen
getrieben, und die Platine braucht Pull-downs an den Invertereingängen.

### Was erkannt wird

Der Dialog *SB-Interface programmieren* (Karte **KNX TP1**) beantwortet drei
verschiedene Fragen:

**Welcher Chip hängt dran?** Der Bootlader liefert auf `J` seine Part-ID. Die
Tabelle in [src/lpc_isp.cpp](src/lpc_isp.cpp) übersetzt sie in einen Typnamen
samt Flash- und RAM-Größe und deckt die ganze LPC11xx-Familie ab. Dazu
kommen Bootlader-Version (`K`) und die 128-Bit-Seriennummer (`N`).

**Ist er schon programmiert?** Zwei unabhängige Aussagen. Der *Blank Check*
(`I 0 0`) sagt, ob Sektor 0 je beschrieben wurde. Ergiebiger ist die
Vektortabelle: Der Bootlader startet ein Anwendungsprogramm nur, wenn die
ersten acht Wörter in Summe null ergeben (UM10398, 26.3.3). Genau das rechnet
das Gerät nach, plus die Plausibilität des ersten Wortes – des initialen
Stapelzeigers, der ins RAM zeigen muss. Ergebnis: *leer*, *startfähiges
Programm* oder *Inhalt ohne gültige Prüfsumme*.

**Ist es die richtige Firmware?** Das kann der Bootlader nicht sagen. Nach
jedem Auftrag fragt das Gerät deshalb als TP-UART nach: `U_Reset.req`, dann
`U_EmuIdentify.req` (`0xFE`). Diesen herstellerspezifischen Service kennt nur
die Selfbus-TP-UART-2-Emulation ab 0.10. Sie antwortet mit Firmware-Version,
sblib-Version, längstem Frame und Namen, in einem Block mit Längenangabe und
Prüfsumme, damit ein Telegramm vom Bus nicht verwechselt werden kann. Ein
echter TP-UART 2 oder NCN512x meldet stattdessen einen Protocol-Error; dann
folgt `U_ProductID.req`, auf den ein TP-UART 2 seine Produkt-ID nennt. Das
Format beschreibt das README der Emulation.

Ergebnis, auf der Karte unter *Schnittstelle*: die Emulation mit Version, ein
anderer TP-UART mit oder ohne Produkt-ID, oder – wenn gar nichts antwortet –
was der Bootlader gefunden hat: *ohne Firmware*, *kein startfähiges Programm*
oder *Firmware antwortet nicht*. Letzteres heißt „da läuft etwas, aber nicht
die TP-UART-Emulation“. Eine Emulation älter als 0.10 kennt die Abfrage
nicht und erscheint deshalb als gewöhnlicher TP-UART. Im Dialog
steht die gemeldete Version neben der, die *Online holen* anbietet.

**Beim Start** läuft dieselbe Abfrage einmal von selbst, sobald die
Hauptschleife dreht: Der KNX-Stack hält dafür einen Augenblick an. Antwortet
kein TP-UART und sind die Steuerleitungen verdrahtet, versucht das Gerät
den ROM-Bootlader. So zeigt sich auch ein LPC1115, der noch nie programmiert
wurde – mit leerem Flash bleibt er ohnehin im Bootlader. Ohne Steuerleitungen
bleibt es bei der TP-UART-Abfrage.

### Programmieren

Angenommen werden **Intel-Hex** und **rohe Binärdateien**, jeweils ab Adresse
0; das erste Byte entscheidet, welches von beidem es ist. Die Datei landet
zunächst nur in einem Zwischenpuffer – geschrieben wird erst nach einem
zweiten, ausdrücklichen Klick.

Der Puffer **wächst mit der Datei** in 4-KiB-Schritten und liegt im PSRAM,
wenn welches da ist. Auf Boards ohne PSRAM kommt er aus dem internen Heap:
Deshalb wird nur die tatsächliche Dateigröße belegt – eine TPUART-Emulation
ist ein Bruchteil der 64 KiB, die ein LPC1115 fassen könnte –, deshalb prüft
das Gerät vorher, ob danach noch 48 KiB frei bleiben, und deshalb wird der
Puffer nach erfolgreichem Schreiben wieder freigegeben. Ein
fehlgeschlagener Versuch behält ihn, damit ein zweiter Anlauf ohne erneutes
Hochladen geht.

Beim Ablegen wird die **Prüfsumme der Vektortabelle** nachgerechnet und, wenn
sie nicht stimmt, gesetzt. Ob ein Werkzeug das schon getan hat, ist von der
Toolchain abhängig; fehlt sie, bleibt der LPC nach dem Reset im Bootlader und
sieht aus wie tot.

Der Ablauf danach folgt dem Protokoll: entsperren (`U`), Sektoren vorbereiten
(`P`), löschen (`E`), dann blockweise 1 KiB ins RAM des LPC (`W`,
UU-kodiert), noch einmal vorbereiten und ins Flash kopieren (`C`). Die
RAM-Kopie liegt danach noch da, also verifiziert ein `M` jeden Block, ohne
etwas ein zweites Mal zu übertragen.

Warum 1 KiB und nicht 4: Der kleinste Vertreter der Familie hat 4 KiB RAM,
und der Bootlader belegt davon die ersten 0x300 Bytes.

### Während ein Auftrag läuft

Die UART kann nicht zwei Herren dienen. Jeder Auftrag bittet deshalb zuerst
`KnxLink::suspend()` um sie. Das setzt nur ein Flag – anhalten darf sich der
Stack ausschließlich selbst, in `loop()` auf dem Haupt-Task, wo er nicht
mitten in einem Telegramm steht. Erst wenn das quittiert ist, öffnet der
Auftrag den Port mit 115200 Baud 8N1.

Danach läuft der umgekehrte Weg: Der LPC wird in sein Anwendungsprogramm
zurückgesetzt, der Port geschlossen, und `resume()` lässt den Haupt-Task den
TP-UART-Reset-Handshake neu fahren – was zugleich die Uhr des Stacks mit dem
gerade neu gestarteten SB-Interface synchronisiert.

Der Auftrag selbst läuft auf einer eigenen Task, damit die Oberfläche
bedienbar bleibt. Sie fragt `/api/lpc` ab, solange `busy` gesetzt ist.

Autobaud: Der Bootlader misst die Bitzeit eines einzelnen `?`. Ein zweites,
das während der Messung eintrifft, ist der häufigste Grund für sporadisches
Scheitern – deshalb genau eines pro Versuch. Drei Versuche, der letzte mit
57600 Baud, falls die Leitung lang oder verrauscht ist.

---

### PSRAM

Die Board-Definition `esp32-s3-devkitc-1` geht von der Variante **N8** ohne
PSRAM aus. Ein **N8R8** hat 8 MB Octal-PSRAM, das sonst unsichtbar bleibt –
`ESP.getPsramSize()` meldet dann 0 und das Dashboard zeigt *nicht aktiviert*.

Eingeschaltet wird es in [platformio.ini](platformio.ini):

```ini
board_build.arduino.memory_type = qio_opi   ; QIO-Flash + OPI-PSRAM
build_flags = -DBOARD_HAS_PSRAM
```

Der Preis sind **GPIO 35, 36 und 37**: Über die spricht das Modul mit dem
PSRAM, für alles andere sind sie damit weg.

Die Firmware startet auch ohne PSRAM, lässt dann aber nur **zwei**
HTTPS-Verbindungen zugleich zu, mit PSRAM zwölf. Für ein Dashboard im Browser
ist das zu wenig. Allokationen bis 4 KB bleiben ohnehin intern
(`CONFIG_SPIRAM_MALLOC_ALWAYSINTERNAL`). Der RMT-Puffer der LED-Kette wird
zusätzlich ausdrücklich intern angefordert: Der Treiber liest ihn aus einem
Interrupt, und PSRAM ist nicht erreichbar, solange der Flash-Cache aus ist.

Genutzt wird es für die **HTTPS-Verbindungen**, den **Protokollpuffer** und den
**Busmonitor**, siehe unten.

### PSRAM aufteilen

Beide Ringe sind die einzigen großen PSRAM-Mieter, und wie viel jeder
bekommt, ist Geschmackssache: Wer einen sporadischen Absturz sucht, will
Protokoll; wer einem Aktor beim Schwatzen zusehen will, Busmonitor. Deshalb
steht die Aufteilung im **Hardware-Profil** (*Hardware → Profil bearbeiten →
Speicheraufteilung*), mit Schiebereglern und einem gestapelten Balken.

| Feld | JSON | Vorgabe |
| --- | --- | --- |
| Protokoll | `log_kib` | 512 KiB |
| Busmonitor | `monitor_kib` | 384 KiB |

Die Summe wird auf `PSRAM − 640 KiB` **gekappt** – die Reserve
(`HW_PSRAM_RESERVE_KIB` in [src/hw_config.h](src/hw_config.h)) geht an die
HTTPS-Verbindungen, zwölf zu je rund 40 KB, und den Zwischenspeicher des
Firmware-Updates. Ein Heap, der erst beim Start des Updates voll ist, ist ein schlechter Ort für diese
Erkenntnis. Das Formular weicht schon beim Tippen aus, statt beim Speichern zu
meckern.

> Gekappt, **nicht** abgewiesen: Ein Profil, das vor diesen Feldern angelegt
> wurde, lädt sie aus den Vorgaben. Würde das zu einem Fehler in
> `validate()` führen, flöge das **ganze** Profil weg – Pins inbegriffen, und
> plötzlich findet das Gerät weder SB-Interface noch W5500. Genau das ist
> einmal passiert; `clampMemory()` ist die Lehre daraus.

`0` schaltet ab: ohne Protokollpuffer bleibt der 4-KiB-Notring im internen
RAM, ohne Monitorring entfällt der Busmonitor. Beides wirkt erst nach einem
Neustart.

Ohne PSRAM bleiben die Werte folgenlos – sie werden trotzdem angenommen und
gespeichert, damit ein Profil zwischen Modulen mit und ohne PSRAM hin- und
hergeschoben werden kann.

> `LogBuffer::begin()` muss laufen, bevor irgendetwas loggen kann – also
> bevor das Hardware-Profil gelesen ist. Die gewählte Größe zieht deshalb
> erst `sysLog.resize()` direkt nach `hwConfig.begin()` nach. Dabei wandern
> nur die neuesten 16 KiB mit: Mehr zu kopieren brächte nichts und hält die
> Sperre unnötig lange.

### Protokollpuffer

Ein Gerät im Verteiler hat keine serielle Konsole angeschlossen. Alles, was
die Firmware ausgibt, landet deshalb zusätzlich in einem Ringpuffer und ist
im Dashboard unter *System → Protokoll* abrufbar.

| | |
| --- | --- |
| mit PSRAM | 512 KiB, im Hardware-Profil einstellbar |
| ohne PSRAM | 4 KiB im internen RAM |

Zwei Quellen speisen ihn: alles, was über `sysLog` geschrieben wird – das ist
der gesamte Firmware-Code und, über `ArduinoPlatform::SerialDebug`, auch der
KNX-Stack – und der ESP-IDF-Log (die `[E][Preferences.cpp:47]`-Zeilen), der
über `esp_log_set_vprintf()` mitgeschnitten wird. Die serielle Ausgabe bleibt
unverändert: `sysLog` schreibt durch.

Der Puffer liegt im RAM und überlebt keinen Neustart. `GET /api/log` liefertdie neuesten 8 KiB als Text, `?bytes=` mehr, `?download=1` setzt zusätzlich
einen Dateinamen. `POST /api/log/clear` leert ihn.

Die Antwort wird **gestückelt** direkt aus dem Ring gesendet: Ein voller
Auszug ist 64 KiB, und als `String` gebaut würde er kurzzeitig das Doppelte an
Heap kosten. Läuft während eines Downloads viel Neues auf, sieht man die Naht
– das ist der Preis dafür, den Puffer nicht doppelt zu halten.

Jede Zeile trägt einen Zeitstempel: `12:34:56` sobald die Uhr steht, davor
`+00:01:23` seit dem Start. Das Pluszeichen unterscheidet beides.

> Im Code steht deshalb `sysLog.printf(...)` statt `Serial.printf(...)`.
> `Serial` selbst bleibt für `begin()`, `flush()` und `setTxTimeoutMs()`.

Kopieren in die Zwischenablage nimmt die Markierung, sonst das ganze
angezeigte Protokoll. `navigator.clipboard` gibt es dabei nur im sicheren
Kontext, den es über `http` nicht gibt – genau wie bei `crypto.subtle` beim
Firmware-Upload. Deshalb der Umweg über ein kurzzeitiges `textarea`.

### Was einen Neustart überdauert

PSRAM ist DRAM: Es braucht ständiges Refresh, und der Startcode initialisiert
den Controller neu. Der große Ringpuffer ist nach jedem Reset leer – daran
lässt sich nichts ändern.

Ein **Reset** überlebt dagegen der **RTC-Slow-Speicher**, den der Startcode
bewusst unangetastet lässt (`RTC_NOINIT_ATTR`). Dort liegt ein zweiter, 3 KiB
großer Ring mit denselben Zeilen. Nach einem Watchdog oder einer Panik steht
darin, was unmittelbar davor passiert ist – im Dashboard über *Vor dem
Neustart*.

Ein **Stromausfall** löscht auch diesen. Ein gültiges Kennzeichen im
RTC-Speicher unterscheidet beide Fälle; fehlt es, wird der Ring verworfen
statt Zufallsdaten anzuzeigen. Geprüft wird das **vor** allem anderen in
`LogBuffer::begin()` – sonst würde die erste Logzeile den Ring mit einem
zufälligen Offset indizieren.

Die erste Zeile nach dem Start nennt den **Neustartgrund** im Klartext
(`power-on`, `software`, `panic`, `task watchdog`, `brownout` …). Damit ist
auch ohne überlebten Ring erkennbar, ob ein Neustart gewollt war.

> Nach einem `upload` über esptool steht dort `power-on` und der Ring ist
> leer: Der Reset über die EN-Leitung löscht auch den RTC-Bereich. Überdauert
> wird nur ein **Software**-Neustart – also Watchdog, Panik oder der Neustart
> aus dem Dashboard.

Was überdauert hat, wird beim Start **vorne in den großen Ring kopiert**,
getrennt durch `----- restart -----`. Das Fenster liest sich dadurch als ein
durchgehendes Protokoll über den Neustart hinweg. Einen eigenen Knopf braucht
der RTC-Teil deshalb nicht; für Werkzeuge bleibt er unter
`GET /api/log/reset` für sich abrufbar.

### Der Ring ist ein Ring

Ist der Puffer voll, überschreibt Neues das Älteste – etwas anderes kann ein
Ringpuffer nicht. Der Füllstand steht unter dem Fenster und weist darauf hin,
sobald überschrieben wird.

Wie schnell das geht, hängt an der Redseligkeit der Firmware. Mit
`-DKNX_LOG_TUNNELING` protokolliert der KNX-Stack **jedes** Telegramm; für
alles außer der Fehlersuche am Tunneling gehört das Flag weggelassen.

### Blättern statt alles laden

Ein halbes Megabyte in einem `<pre>` macht das Blättern zäh. Das Dashboard
hält deshalb nur einen **Ausschnitt von 48 KiB** – ungefähr doppelt so viel
wie sichtbar, je ein Viertel als Reserve davor und dahinter. Wer an einen
Rand blättert, bekommt den nächsten Abschnitt nachgeladen, während am anderen
Ende einer wegfällt.

Dafür kennt der Puffer **absolute Positionen**: `written()` zählt alle je
geschriebenen Bytes, gehalten wird `[oldest(), written())`. `GET /api/log`
nimmt deshalb ein `from=` und liefert die aktuelle Lage in den Kopfzeilen
`X-Log-From`, `X-Log-Oldest` und `X-Log-Written` zurück. Ohne `from` antwortet
es wie bisher mit dem Ende.

Hat der Schreiber den Leser überholt, setzt `copyFrom()` die Position auf den
ältesten noch vorhandenen Eintrag – der Ausschnitt springt dann, statt Bytes
auszugeben, die inzwischen etwas anderes bedeuten.

Nur der **Download** holt den ganzen Puffer; er geht gestückelt und kennt
diese Grenze nicht.

Zu den Kosten: Geschrieben wird ein Byte pro Zeichen über den RTC-Bus,
zusätzlich zum Hauptring. Bei einem Protokoll, das ein paar Zeilen pro Sekunde
produziert, sind das einige Mikrosekunden – gemessen an dem, was ein
unerklärter Neustart sonst an Suche kostet, ist das nichts. Abschaltbar ist es
trotzdem.

### Speicherung

Die Einzelfelder liegen als **einzelne NVS-Schlüssel**, nicht als JSON-Blob.
JSON ist nur das Transportformat für das Dashboard: Geparst wird einmal beim
Annehmen, nie im Startpfad. Ein abgeschnittener oder beschädigter Blob kann den
Start daher nicht verhindern.

Die vier Listen sind die Ausnahme – sie liegen als rohe Struktur-Arrays. Damit
eine geänderte Struktur nicht als Pin-Nummern fehlgedeutet wird, trägt der
Satz eine Layout-Kennung (`IO_VERSION`), und jede Blob-Länge wird gegen die
erwartete Größe geprüft. Passt etwas nicht, fällt der **komplette** Satz auf
die Image-Vorgaben zurück. Eine halb gelesene Liste wäre schlimmer als gar
keine: Zähler und Array widersprächen sich, und `pinMode()` bekäme, was
zufällig im Flash stand.

### Startreihenfolge

`HwConfig::begin()` läuft ganz vorn in `setup()` – vor Improv, vor Ethernet,
vor KNX; nur der Protokollpuffer und die Zeitzone stehen davor. Es entscheidet
über die Pins, kostet rund 20 ms, und das Improv-Fenster bleibt damit
innerhalb der zwei Sekunden, die ESP Web Tools abwartet.

---

## Busmonitor

Zeichnet die Telegramme beider Seiten auf – TP1, IP oder beide – und zeigt sie
in einem eigenen Fenster mit Filtern. Gedacht für die Frage, die kein Zähler
beantwortet: *Was genau läuft da über den Bus, und wer fängt an?*

### Warum der Stack dafür gepatcht werden muss

Der Stack hat keinen Weg, ein Telegramm nach außen zu geben. Am nächsten kommt
`KNX_ACTIVITYCALLBACK`, aber dessen Rückruf trägt nur **Richtung und
Netz-Index** – genug, um die Buslast zu zählen, nicht, um sie zu zeigen.

[scripts/patch_knx.py](scripts/patch_knx.py) setzt deshalb einen sechsten
Patch in `data_link_layer.cpp`, an drei Stellen:

| Stelle | Was dort vorbeikommt |
|---|---|
| `frameReceived()` | jedes empfangene Telegramm, auf der Schicht, die es empfing |
| `sendTelegram()` | jedes gesendete, unmittelbar vor dem Medium |
| `dataRequestFromTunnel()` | was über einen Tunnel hereinkommt |

Die dritte Stelle braucht eine Unterdrückungsflagge: Sie ruft ihrerseits
`frameReceived()` für die lokale Zustellung auf, was dasselbe Telegramm ein
zweites Mal in die Liste schriebe.

**Sie bekommt eine eigene Seite: `Tunnel`.** Weder *IP* noch *TP* wäre dort
ehrlich – das Telegramm kommt über IP herein, wird aber auf der Schicht
zugestellt, an der der cEMI-Server hängt, und das ist laut `bau091A.cpp` die
**TP**-Schicht (`_cemiServer.dataLinkLayer(_dlLayerSecondary)`, Kommentar
dort: *„Secondary I/F is the important one!“*). Ursprünglich stand hier eine
fest verdrahtete `0` (= IP). Die Folge war eine Aufzeichnung, in der auf der
TP-Seite nie ein Empfang auftauchte und ein Telegramm scheinbar auf derselben
Seite wieder hinausging, auf der es hereinkam – was ein Koppler nie tut. Das
hat beim Suchen der Telegrammschleife oben **zweimal** in die falsche Richtung
geführt.

> Wer eine Aufzeichnung deutet, sollte das im Kopf haben: `Tunnel` ist die
> Übergabe durch einen Tunnel-Client, `IP` der Routing-Multicast, `TP` die
> Busleitung.

Beide Symbole sind in [src/bus_monitor.cpp](src/bus_monitor.cpp) definiert,
nicht im Stack. Findet der Patch seine Anker nicht mehr, kostet das den
Monitor seine Eingabe, nicht den Build. Welcher der beiden Fälle vorliegt,
sagt das Define `SBIP_MONITOR_HOOK`, das derselbe Patch setzt – das Dashboard
schreibt dann „Stack-Hook fehlt“ statt eine leere Liste zu zeigen.

### Auch was der Koppler nicht quittiert

Ein programmierter Koppler nimmt vom Bus nur, was er quittiert: Gruppenadressen
aus der Filtertabelle und Einzeladressen der anderen Seite. Das entscheidet
`isAckRequired()` nach dem siebten Byte, und der TP-UART-Treiber des Stacks
verwirft alles andere, bevor es `frameReceived()` erreicht. Unprogrammiert
fiel das nicht auf, weil dort alles weitergeleitet und damit quittiert wird;
nach dem ETS-Download fehlte im Monitor plötzlich der größte Teil der Linie,
bei einem Linienscan etwa die Antworten der Geräte untereinander.

Patch 13 reicht diese Telegramme in `processRxFrame()` an denselben Hook
weiter – nur an ihn: Sie bleiben unquittiert und ungeroutet. Das Echo des
eigenen Sendens bleibt draußen, das hat `sendTelegram()` schon als TX
eingetragen. Nebenbei zählt die Buslast damit wieder die ganze Linie.

### Der Aufzeichnungspfad darf nichts tun

`capture()` läuft im Haupttask, mitten in `knx.loop()`, direkt neben der
TP-UART-Zeitbedingung. Dort passiert deshalb nur: Zustand prüfen, Seite
prüfen, `memcpy` der rohen cEMI-Bytes, Zähler hochzählen. **Kein**
Formatieren, keine Speicheranforderung, kein `String`.

Das Zerlegen in Adressen, Priorität, Dienst und Nutzdaten macht der
Web-Handler, wenn jemand hinsieht. Ein Telegramm kostet im Ring 48 Byte: vier
Byte Zeitstempel, vier Byte Kopf und 40 Byte rohes cEMI. Ein Standard-Telegramm
mit voller APDU ist 25 Byte lang, wird also nie abgeschnitten; nur erweiterte
Rahmen sind es, und die tragen ihre wahre Länge mit.

### PSRAM oder gar nicht

Der Ring liegt **ausschließlich im PSRAM**. Der interne Heap hat an dieser
Stelle etwa 200 KiB frei, und den gegen ein Diagnosewerkzeug einzutauschen
wäre die falsche Reihenfolge: Er hält die Tunnelverbindungen und den Webserver
am Leben.

Wie groß er ist, steht im Hardware-Profil (siehe *PSRAM aufteilen*). Die
Vorgabe sind **384 KiB**, also 8000 Telegramme – bei 30 Telegrammen pro
Sekunde, einer gut ausgelasteten TP1-Linie, rund vier Minuten Dauerverkehr.
Unter 200 Telegrammen lohnt der Block nicht, dort bleibt der Monitor aus.

Ohne PSRAM bleibt er ebenfalls aus. Das ist kein Verlust an Diagnose, sondern
ein Verweis: Der **Gruppenmonitor der ETS** kann dasselbe, und dieses Gerät
ist als Schnittstelle dafür ohnehin eingetragen.

### Der Busmonitor der ETS bleibt leer
Der **Gruppenmonitor** der ETS funktioniert über dieses Gerät, der
**Busmonitor** nicht. Das ist keine Fehlfunktion, sondern eine fehlende
Funktion des Stacks: Ein Busmonitor-Tunnel ist eine eigene Verbindungsart,
und `IpDataLinkLayer` nimmt ausschließlich `TUNNEL_LINKLAYER` (0x02) an:

```cpp
if (connRequest.cri().type() == TUNNEL_CONNECTION && connRequest.cri().layer() != 0x02)
{
    //We only support 0x02!
    KnxIpConnectResponse connRes(0x00, E_TUNNELING_LAYER);
```

Die Absage ging bislang wortlos hinaus – die Erklärung lag hinter
`KNX_LOG_TUNNELING`, das hier nicht gesetzt ist. Deshalb sah es so aus, als
käme einfach nichts an. Jetzt steht es im Protokoll:

```
sbip: tunnel refused - only LinkLayer is supported, the ETS bus monitor
cannot work over this device
```

Für das Mitlesen des Busverkehrs ist der eingebaute Busmonitor da, der
denselben Zweck erfüllt und zusätzlich die IP- und Tunnelseite zeigt.

### Sofort oder auf Trigger

| Start | Verhalten |
|---|---|
| **sofort** | zeichnet ab dem Klick auf |
| **bei Gruppenadresse** | wartet auf ein Telegramm an diese Adresse |
| **bei Wiederholung** | wartet auf einen wiederholten Rahmen (CTRL1 Bit 5 gelöscht) |
| **bei KNX Data Secure** | wartet auf einen gesicherten Rahmen (APCI 0x3F1) |

Dazu **Telegramme davor** und **Telegramme danach**. Der Vorlauf ist der
eigentliche Wert eines Triggers: Was zu einem Ereignis geführt hat, kann
niemand mehr aufzeichnen, wenn es passiert ist. Der Ring läuft deshalb schon
im Zustand *wartet*, begrenzt auf die eingestellte Anzahl; erst der Auslöser
hebt die Begrenzung auf. Der Nachlauf begrenzt, wie viele Telegramme nach dem
Auslöser noch aufgenommen werden – 0 heißt „bis zum Anhalten".

**Anhalten und wieder starten setzt fort.** Geleert wird nur auf Knopfdruck.
Die Folgenummern bleiben über die Pause hinweg monoton, es geht also nichts
durcheinander. Nur wenn *Bei vollem Puffer anhalten* gesetzt und der Ring voll
ist, wird ein Start abgewiesen – er würde beim nächsten Telegramm sofort wieder
enden.

### Was die ETS mehr kann

Der ETS-Busmonitor bietet als Auslöser zusätzlich *Acknowledged*, *Not
acknowledged*, *Negatively acknowledged*, *Invalid*, *Unknown source address*,
*Unknown destination address*. Davon ist hier nichts nachrüstbar, und der Grund
liegt eine Ebene tiefer:

* **Quittungen** erzeugt das SB-Interface **autonom**. Das ACK-Zeitfenster von
  rund 1,4 ms lässt keinen UART-Roundtrip zum ESP32 zu – der Host erfährt nie,
  wie quittiert wurde. Siehe *Grenzen gegenüber einem NCN5130-Gateway*.
* **Ungültige Telegramme** verwirft der Stack, bevor `frameReceived()` läuft.
  Am Haken kommt nur an, was die Prüfsumme bestanden hat; die Zahl der
  verworfenen steht als Zähler auf der Startseite.
* **Unbekannte Adressen** setzen ein Projekt voraus. Das Gerät kennt nur seine
  Filtertabelle, und die enthält Adressen ohne Namen.

### Anzeige

Wie beim Protokollfenster hält der Browser nur einen **Ausschnitt**, hier 400
Telegramme, adressiert über absolute Folgenummern. `GET /api/monitor/frames`
nimmt `from=` und `max=` und gibt die Lage in `X-Mon-Oldest` und
`X-Mon-Written` zurück. Die Antwort ist gestückelt und wird Eintrag für
Eintrag formatiert – 200 Telegramme als ein `String` wären 20 KiB auf einem
Heap, der etwas Besseres zu tun hat.

Der Filter über Seite, Richtung, Adressart, Quelle, Ziel und Dienst wirkt
**auf das Geladene**, nicht auf die Aufzeichnung. Was aufgezeichnet wird,
entscheidet allein die Seitenauswahl im Gerät. Der CSV-Export gibt genau das
aus, was der Browser hält – sonst passten Anzeige und Datei nicht zusammen.

Farbe trägt zwei Aussagen, ohne zu wiederholen, was danebensteht: Die **linke
Kante** nennt die Seite – grün TP, blau IP – und eine **getönte Zeile** heißt
gesendet. Ein Klick auf eine Zeile hebt alles zur selben Gruppenadresse hervor,
ein zweiter hebt es wieder auf.

### Die Spalte „Wert" ist ein Vorschlag

Ein Koppler kennt den **Datenpunkttyp** einer Gruppenadresse nicht. Der steht
im ETS-Projekt; die Filtertabelle, die das Gerät bei einem Download bekommt,
enthält ausschließlich Adressen. Gedeutet wird deshalb nach der Länge der
Nutzdaten:

| Länge | Deutung |
|---|---|
| ≤ 6 Bit | Aus / Ein (DPT 1.x), sonst der 4-Bit-Wert (DPT 3.x) |
| 1 Byte | Rohwert (DPT 5.010) und Prozent aus 0…255 (DPT 5.001) |
| 2 Byte | KNX-Gleitkomma (DPT 9.x) und Rohwert (DPT 7.001) |
| 3 Byte | Uhrzeit (DPT 10.001) **und** Datum (DPT 11.001), wenn beides passt |
| 4 Byte | IEEE-Gleitkomma (DPT 14.x) und vorzeichenlos (DPT 12.001) |
| 14 Byte | Zeichenkette (DPT 16.000) |

Jede Angabe nennt den Typ, aus dem sie stammt, damit sichtbar bleibt, dass es
eine Annahme ist. Die Spalte **Bits** daneben sagt, wie breit die Nutzdaten
sind; bei bis zu sechs Bit steht `≤ 6`, weil die tatsächliche Breite – ein Bit
bei DPT 1, vier bei DPT 3 – nirgends im Telegramm steht.

### Die Spalte „Dienst" nennt zuerst die Transportschicht

Vor der APCI steht die **TPCI**, und die zu überspringen war ein Fehler mit
Folgen: Ein `T_Connect` besteht aus einem einzigen Byte. Wer trotzdem ein
zweites liest, bekommt APCI 0x000 – also `GroupValueRead`. Jeder
Verbindungsaufbau der ETS stand damit als Gruppentelegramm in der Liste,
obwohl es reiner Punkt-zu-Punkt-Verkehr ist:

```
Tunnel;TX;1.1.5;1.1.0;GroupValueRead      <- in Wirklichkeit T_Connect
```

Erkannt werden jetzt `T_Connect`, `T_Disconnect`, `T_ACK` und `T_NAK`.

Dazu kommt: `GroupValueRead`, `-Response` und `-Write` gibt es **nur** zu
einer Gruppenadresse. Steht im Ziel eine physikalische Adresse, bedeutet
dieselbe APCI etwas anderes, und die Spalte zeigt dann `APCI 0x0xx` statt
eines Namens, den das Telegramm nicht trägt.

**Und die kurzen Dienste tragen ihren Wert in der APCI.** Bei einem
Gruppentelegramm mit bis zu sechs Bit Nutzdaten stehen nur die oberen vier
Bit für den Code, die unteren sechs sind der Wert. Ein Vergleich über das
ganze Wort traf deshalb `GroupValueWrite` mit dem Wert 0 (`0x080`), aber
nicht mit dem Wert 1 (`0x081`) – ausgerechnet jedes zweite Ein-/Aus-Telegramm
stand ohne Dienstnamen in der Liste:

```
IP;RX;0.0.3;0/0/1;low;;01;              <- Einschalten, ohne Namen
IP;RX;0.0.3;0/0/1;low;GroupValueWrite;00;Aus (1.x)
```

Unterhalb von `0x0C0` wird die APCI deshalb auf ihre oberen vier Bit maskiert.

> Praktisch heißt das: Wer im Monitor nach echtem Gruppenverkehr sucht, achtet
> auf ein Ziel in der Form `1/2/3`. Ziele wie `1.1.0` sind Punkt-zu-Punkt,
> `0/0/0` ist ein Broadcast – beides erscheint im **Gruppenmonitor der ETS**
> grundsätzlich nicht.

Bei 1 Bit und 2 Byte trifft die Deutung fast immer, bei 1 Byte ist sie
mehrdeutig, und bei 3 Byte lassen sich Uhrzeit und Datum grundsätzlich nicht
unterscheiden – dann stehen beide da. Die Rohbytes bleiben deshalb in der
Spalte daneben stehen. `GroupValueRead` wird nicht gedeutet: Die Null darin ist
Füllung, kein Wert.

Gestempelt wird mit der Betriebszeit, nicht mit der Uhrzeit: Eine Zeitzone hat
im Aufzeichnungspfad nichts zu suchen. Steht die Uhr, rechnet der Browser aus
`now_ms` und `epoch_ms` die Tageszeit; sonst bleibt `+hh:mm:ss.mmm` stehen.
Beide Werte kommen **in Millisekunden und direkt nacheinander gelesen** aus
demselben Statusabruf – mit einer Epoche in ganzen Sekunden schwankte die
Differenz zwischen zwei Abrufen um bis zu eine Sekunde, was sich als
springende Sekundenbruchteile beim Neuladen zeigte.

Die Spalte daneben zeigt den Abstand zum vorigen **angezeigten** Telegramm –
für die Frage nach Wiederholungen und Stürmen die eigentlich interessante
Zahl.

### Ein Telegramm von Hand senden

Unter den Filtern sitzt ein kleines Sendefeld: Gruppenadresse, Wert als
Hex-Oktette, Knopf. Gedacht für die Gegenprobe – schaltet der Aktor, wenn das
Telegramm nachweislich auf dem Bus liegt?

**Datenpunkttypen kommen darin nicht vor, und das ist keine Bequemlichkeit.**
Das Gerät kennt sie nicht: Sie stehen im ETS-Projekt, die geladene
Filtertabelle enthält nur Adressen. Ein Feld „Prozent“ wäre also geraten. Der
Wert geht als rohe Oktette hinaus, deuten muss ihn der Empfänger – `01` bzw.
`00` zum Schalten, `80` für 50 %.

Ein Haken wählt die **kurze Form**: Ein Wert von höchstens sechs Bit reist
normalerweise in der APCI selbst, und genau so sendet die ETS beim Schalten
und Dimmen. Manche Geräte verstehen nur diese Form. Das Feld schaltet sich von
selbst ab, sobald der Wert nicht mehr hineinpasst.

Der Auftrag wird **nicht** im Web-Handler ausgeführt. `queueGroupValue()` legt
ihn ab, `KnxLink::loop()` baut und sendet den Rahmen im Haupttask – dieselbe
Regel wie beim Hardware-Profil: Am KNX-Stack rührt nur der Task, dem er
gehört. Kommt eine zweite Anfrage, bevor die erste heraus ist, antwortet der
Endpunkt mit 503 statt zu überschreiben.

Gesendet wird auf **beiden** Seiten, TP1 und Routing-Multicast, mit der eigenen
physikalischen Adresse als Absender – so wie ein Koppler ein selbst erzeugtes
Telegramm behandelt.

Direkt danach kommen `statusLed.begin()` und `buttonService.begin()`: Beide
brauchen das Profil für ihre Pins, und die Anzeige soll stehen, solange der
laute Teil des Starts läuft. `ethInterface.begin()` läuft vor
`netManager.begin()` – nur deshalb kann dort geprüft werden, ob WLAN
überhaupt abgeschaltet bleiben darf.

Ein Detail: Die UART-Nummer ist ein **Konstruktor-Argument** von
`HardwareSerial`. Statische Objekte entstehen aber vor `setup()` – also lange
bevor das Profil bekannt ist. Der Port wird deshalb in `KnxLink::begin()`
dynamisch angelegt und dem Platform-Objekt per `knxUart()` untergeschoben.

> **Zum Präfix:** In `-DSBIP_KNX_RX_PIN=16` ist `-D` der Compiler-Schalter
> „Define“ und `SBIP_` das Projekt-Präfix (SelfBus IP). Frühere Fassungen
> nutzten `GW_`, was zusammen mit dem Schalter wie ein Token „DGW“ aussah.

---

## Build

### Entwicklungsumgebung einrichten

Getestete Kombination:

| Komponente | Version |
| --- | --- |
| VS Code + Extension **PlatformIO IDE** (`platformio.platformio-ide`) | PlatformIO Core 6.1.19 |
| Plattform | pioarduino 54.03.21 |
| Arduino-ESP32 | 3.2.1 (ESP-IDF 5.4.2) |
| Git | beliebig, wird für den Build-Hash gebraucht |

1. **VS Code** installieren, darin die Extension *PlatformIO IDE*. Sie bringt
   eine eigene Python-Umgebung unter `~/.platformio/penv` mit; eine separate
   Python-Installation ist nicht nötig.
2. **Repository klonen.** Ohne Git-Historie funktioniert der Build zwar, aber
   [scripts/version_bump.py](scripts/version_bump.py) trägt dann weder
   Buildnummer noch Commit-Hash in `src/build_info.h` ein.
3. **Proxy** – nur in Netzen ohne direkten Internetzugang. PlatformIO liest im
   Terminal ausschließlich die Umgebungsvariablen, die VS-Code-Einstellung
   `http.proxy` wirkt dort *nicht*:

   ```powershell
   # Windows (PowerShell), dauerhaft für den Benutzer
   [Environment]::SetEnvironmentVariable("HTTP_PROXY","http://proxy:8080","User")
   [Environment]::SetEnvironmentVariable("HTTPS_PROXY","http://proxy:8080","User")
   ```

   ```bash
   # Linux/macOS, dauerhaft in ~/.profile bzw. ~/.bashrc
   export HTTP_PROXY=http://proxy:8080
   export HTTPS_PROXY=http://proxy:8080
   ```

4. **Ersten Build starten.** Plattform, Toolchains und Framework (zusammen gut
   1,5 GB) werden dabei automatisch geholt – die Plattform-URL steht in
   [platformio.ini](platformio.ini) und ist auf eine feste Release-Version
   gepinnt. Rechne beim ersten Mal mit einigen Minuten pro Ziel.

Die Registry-Plattform `espressif32` wird **nicht** verwendet: Sie liefert
weiterhin Arduino-Core 2.0.x, und dort fehlt die halbe API dieses Projekts –
`ETH.begin(ETH_PHY_W5500, …, SPI, …)`, `ETH.hasIP()`, `ETH.setDefault()` sowie
die mbedTLS-3-Signaturen in [src/fw_hash.cpp](src/fw_hash.cpp). Core 2.0.x
kennt zudem nur RMII-PHYs und kann einen W5500 gar nicht ansprechen.

### Bekannte Stolpersteine

**`TypeError: ParamType.get_metavar() missing 1 required positional argument`**
beim Erzeugen von `bootloader.bin`. Das mitgelieferte `tool-esptoolpy` 5.0.0
ist mit Click ≥ 8.2 inkompatibel. Einmalig in der PlatformIO-Umgebung:

```powershell
# Windows
& "$env:USERPROFILE\.platformio\penv\Scripts\python.exe" -m pip install "click==8.1.8"
```

```bash
# Linux/macOS
~/.platformio/penv/bin/python -m pip install "click==8.1.8"
```

**`error: unrecognized arguments: --ng`** bei `pio run -t metrics`. Umgekehrter
Fall derselben Art: Die Plattform ruft `esp_idf_size --ng` auf, ein Flag aus
der 1.x-Reihe, das in `esp-idf-size` 2.x entfernt wurde – dort ist das Format
Standard. Auf die passende Version zurück:

```powershell
# Windows
& "$env:USERPROFILE\.platformio\penv\Scripts\python.exe" -m pip install "esp-idf-size==1.6.1"
```

```bash
# Linux/macOS
~/.platformio/penv/bin/python -m pip install "esp-idf-size==1.6.1"
```

**`fatal error: Network.h: No such file or directory`** darf nicht auftreten –
dagegen wirkt [scripts/framework_includes.py](scripts/framework_includes.py),
das über `extra_scripts` eingebunden ist. Die Arduino-3.x-Bibliotheken
inkludieren sich gegenseitig, deklarieren das aber nicht in ihren
`library.properties`. Sobald der Library Dependency Finder sie als eigene
Libraries einzieht – hier über `knx` und `ESPAsyncWebServer`, die `WiFi.h`
einbinden –, fehlen ihnen die Pfade zueinander.

**Änderungen an `platformio.ini`** verwerfen `.pio/build` vollständig. Danach
bauen alle Ziele neu, nicht nur das geänderte.

### Bauen

```
pio run -e esp32s3
```

**`patch_asynctcp.py`** hängt TLS zwischen AsyncTCP und den Webserver und passt
dafür zu genau einer Version, `AsyncTCP @ 3.6.1`. Stimmt der Quelltext nicht,
bricht der Build ab, statt eine Firmware ohne Verschlüsselung zu liefern.

Der Pre-Script [scripts/version_bump.py](scripts/version_bump.py) erzeugt
`src/build_info.h` mit Buildnummer, Git-Hash und Bauzeit. Die Nummer ist die
Zahl der Commits bis zu diesem Stand plus 1000: Derselbe Commit hat immer
dieselbe. Ein `+` hinter dem Hash heißt, dass nicht eingecheckte Änderungen
darin stecken. Ohne Git oder in einem flachen Klon (`--depth`) ist sie 0.

### Werkstatt im Browser

```bash
python scripts/gui.py
```

öffnet eine Seite für alles, was vor dem laufenden Gerät passiert:

| Bereich | Was dort geht |
|---|---|
| Schlüssel | anlegen, von einer Smartcard übernehmen, auflisten, sperren; PIN der Smartcard setzen und ändern |
| Release | Version setzen, bauen, signieren |
| Gerät vorbereiten | Firmware und Voreinstellungen [über USB aufspielen](#voreinstellungen-mitgeben) |

Erreichbar ist die Seite nur von diesem Rechner und nur mit der Adresse, die im
Terminal steht. Eingecheckt oder veröffentlicht wird von dort nichts, die Seite
zeigt die Git-Befehle zum Kopieren. Die Arbeit machen dieselben Skripte wie im
Terminal, beides lässt sich also mischen.

[scripts/gui.py](scripts/gui.py) braucht nur, was PlatformIO mitbringt. In einem
VS Code aus Flathub gehört der Aufruf in dessen Terminal.

### Release bauen und signieren

Ein Release ist ein Befehl, oder ein Knopf in der
[Werkstatt](#werkstatt-im-browser):

```bash
python scripts/release.py
```

[scripts/release.py](scripts/release.py) zeigt, welchen Schlüsseln das Release
vertrauen wird, fragt nach dem Passwort, baut, signiert, prüft die Signatur und
sagt, was danach einzuchecken ist. Gebaut und signiert wird auf dem eigenen
Rechner, GitHub verteilt nur die fertigen Dateien. Wer dort eindringt, kann sie
austauschen, aber nicht signieren.

Vorher gehört die Version in
[include/interface_config.h](include/interface_config.h) erhöht
(`FIRMWARE_VERSION`) und alles eingecheckt: Aus nicht eingecheckten Quellen
signiert das Skript nichts. Liegt eine Datei desselben Namens bereits im Git,
warnt es.

| Aufruf | Wirkung |
|---|---|
| `release.py` | alle Umgebungen bauen und signieren |
| `release.py --card` | dasselbe mit der Smartcard; ohne Schlüsseldatei die Vorgabe |
| `release.py -e esp32s3` | nur diese Umgebung |
| `release.py --no-build` | nur signieren, was schon gebaut ist |
| `release.py --key DATEI` | Schlüsseldatei von einer anderen Stelle |
| `release.py --keys` | zeigen, wer signieren darf |
| `release.py --new-key` | Schlüsseldatei anlegen und eintragen |
| `release.py --new-key --card` | Schlüssel einer Smartcard eintragen |
| `release.py --card-pin` | PIN der Smartcard setzen oder ändern |
| `release.py --revoke` | Schlüssel sperren; zeigt die Namen und fragt nach |

Ergebnis in `release/`:

```
firmware_esp32s3_<Version>.bin
manifest.json
```

#### Die Schlüssel

Wer Releases macht, hat einen eigenen Schlüssel mit eigenem Passwort, entweder
als Datei oder auf einer Smartcard. Die öffentlichen Hälften stehen alle in
[include/firmware_keys.h](include/firmware_keys.h), über diese Liste kennt sie
jedes Gerät. Jeder gültige Schlüssel darf allein signieren.

Die Datei liegt außerhalb des Repositorys in `~/.config/sbip/firmware-key.pem`
und ist mit dem Passwort verschlüsselt. Nötig ist `openssl` im Pfad; unter
Windows bringt Git es mit, in `C:\Program Files\Git\usr\bin`.

* **Sichern:** Datei und Passwort in den Passwortmanager, dazu eine Kopie der
  Datei auf einen USB-Stick.
* **Neuer Rechner:** die Datei aus der Sicherung an dieselbe Stelle legen.
  Fehlt sie, nennt das Skript den Ort.
* **Von Anfang an zwei Schlüssel:** Geht einer verloren oder wird gestohlen,
  erreicht der andere die Geräte noch. Mit nur einem bleibt dann der Upload von
  Hand an jedem Gerät.
* **Weiterer Schlüssel:** `--new-key`, danach die Liste einchecken. Ausgelieferte
  Geräte lernen ihn erst mit dem nächsten Release, und das muss deshalb noch ein
  Schlüssel signieren, den sie schon kennen. Das Skript achtet darauf: Es
  vergleicht mit dem Manifest des letzten eingecheckten Releases.
* **Eigener Fork:** die Einträge aus der Liste nehmen und mit `--new-key` einen
  eigenen anlegen. Die eigenen Geräte nehmen danach nur noch die eigenen
  Updates.

> Ein Gerät, das ein Release übersprungen hat, kennt auch dessen neue Schlüssel
> nicht. Wer den Schlüssel wechselt, signiert deshalb am besten noch eine Weile
> mit dem alten.

Eine Signatur gilt für alles, was im Image steckt, auch für die Bibliotheken.
Deshalb stehen sie in [platformio.ini](platformio.ini) alle auf einem festen
Stand und nicht auf einem Branch. Sie gilt auch für die Schlüsselliste: Steht
beim Signieren ein unbekannter Name darin, nicht weitermachen.

#### Einen Schlüssel sperren

```bash
python scripts/release.py --revoke
```

Das Skript zeigt alle Schlüssel und fragt nach dem Namen.

Der gesperrte Eintrag bleibt mit dem Datum in der Liste. Ein Gerät mit dieser Firmware
lehnt Updates mit dem gesperrten Schlüssel ab und nennt ihn im Protokoll beim
Namen; derselbe Schlüssel lässt sich nicht wieder eintragen. Danach die Liste
einchecken, `FIRMWARE_VERSION` erhöhen und ein Release mit einem anderen
Schlüssel veröffentlichen.

> **Die Sperre steckt in der Firmware.** Ein Gerät vertraut dem gesperrten
> Schlüssel, bis es dieses Release installiert hat. Nach einem Diebstahl also
> die Geräte zügig aktualisieren.

#### Mit einer Smartcard signieren

Der Schlüssel verlässt die Karte nie, und die PIN wird am Kartenleser
eingegeben, nicht am Rechner. Vorgesehen sind TeleSec-Karten mit
IDKey-Anwendung (MyCard) in einem Leser mit Tastenfeld, unter Linux mit
laufendem `pcscd`. Ein Leser ohne Tastenfeld wird abgelehnt.

Zum Einrichten gehört eine **eigene Karte**:

1. **PIN setzen**, in der [Werkstatt](#werkstatt-im-browser) oder mit
   `--card-pin`. Eine neue Karte hat noch keine, und das wird beim Lesen
   erkannt.
2. **Schlüssel übernehmen**, ebenfalls in der Werkstatt oder mit
   `--new-key --card`. Zur Auswahl stehen alle sechs Plätze, und der gewählte
   wird mit einer Signatur ausprobiert.

Nach der PIN fragt ein Release erst, wenn der Build fertig ist.

**Die Schlüssel stammen vom Hersteller.** Jede Karte hat ihre eigenen, und
auslesen lassen sie sich nicht. Selbst welche erzeugen geht auf einer MyCard mit
TCOS 3 nicht, auch nicht mit der Software von TeleSec: Die Karte gibt ihre
Schlüssel nur zum Rechnen frei, und was die Software als neu erzeugt meldet, ist
der vorhandene von Platz 1. Es bleibt also das Vertrauen, dass der Hersteller
keine Kopie behalten hat. Ohne das geht es mit einer Schlüsseldatei.

Eine PIN hat 6 bis 8 Ziffern. Ändern lässt sie sich auf demselben Weg, dann
fragt der Leser zuerst nach der alten. Er muss das mit seinem Tastenfeld können
(`FEATURE_MODIFY_PIN_DIRECT`), über die Tastatur des Rechners geht es
absichtlich nicht.

> Eine MyCard mit TCOS 3 kann nur RSA-2048. Das BSI empfiehlt für neue
> Anwendungen mindestens 3000 Bit. Dafür lässt sich dieser Schlüssel nicht vom
> Rechner kopieren, anders als eine Schlüsseldatei samt mitgelesenem Passwort.

Schließt die Karte doch noch etwas anderes auf, zum Beispiel eine Festplatte,
geht das nicht kaputt. [scripts/tcos_card.py](scripts/tcos_card.py) ist darauf
ausgelegt:

* Es sendet nur Kommandos aus einer festen Liste. Sie lesen und rechnen, keines
  davon legt auf der Karte etwas an, ändert oder löscht. Einzige Ausnahme ist
  die PIN, und die nur, wenn jemand sie setzen oder ändern will.
* Den letzten PIN-Versuch rührt es nicht an, auch nicht zum Ändern. Nach drei
  falschen Eingaben ist eine solche Karte endgültig gesperrt, mit allem, was sie
  sonst öffnet. Die richtige PIN an anderer Stelle setzt den Zähler zurück.

Die PIN und ihr Zähler gelten aber für die ganze Karte: Eine geänderte PIN ist
auch dort die neue, wo die Karte sonst benutzt wird. Deshalb besser getrennt.

#### Das Manifest

Es ist nach **Chipfamilie** geschlüsselt, genau wie `UPDATE_CHIP_KEY` in
[src/ota_service.cpp](src/ota_service.cpp) – ein Gerät sucht immer nur seinen
eigenen Eintrag. `esp32s3_trace` bekommt deshalb eine Datei, aber **keinen**
Manifest-Eintrag: Den hat schon `esp32s3`.

Die Buildnummer steht als `build` im Manifest. Das Gerät liest sie nicht, aber
sie beantwortet später die Frage, welcher Stand das eigentlich war. Auch `keys`
ist nur für das Skript da: die Schlüssel, die Geräte mit diesem Release kennen.

> Binärdateien im Repository lassen es wachsen. Wer das vermeiden will, hängt
> dieselben Dateien an ein **GitHub-Release** und trägt dessen Download-URL als
> `update_url` ein – das Manifest bleibt unverändert, nur die Adresse ändert
> sich.

### Partitionslayout

[partitions_8mb.csv](partitions_8mb.csv) belegt 8 MB. Auf Modulen mit 16 MB gilt
dieselbe Tabelle, der Rest bleibt frei.

| Partition | Adresse | Größe | Inhalt |
| --- | --- | --- | --- |
| `nvs` | `0x9000` | 20 KiB | WLAN-Zugang, Hardware-Profil, Einstellungen |
| `otadata` | `0xe000` | 8 KiB | welcher App-Slot startet |
| `app0` | `0x10000` | 3968 KiB | Firmware |
| `knxcfg` | `0x3F0000` | 32 KiB | ETS-Programmierung |
| `coredump` | `0x3F8000` | 32 KiB | Speicherabbild nach einem Absturz |
| `app1` | `0x400000` | 3968 KiB | Firmware, zweiter Slot |
| `certs` | `0x7E0000` | 64 KiB | Zertifikat und Schlüssel für HTTPS |
| `preset` | `0x7FC000` | 16 KiB | [Voreinstellungen](#voreinstellungen-mitgeben) für den ersten Start, danach leer |

Zwei vollständige Slots sind Absicht: Nur mit ihnen gibt es ein Update über das
Netz und den Rollback, der ein fehlerhaftes Update abfängt.

#### Umstieg von einer Firmware mit altem Layout

> **Der Wechsel geht nicht über OTA.** Die Partitionstabelle liegt außerhalb
> jeder Partition und wird nur über USB geschrieben.

| Bisheriges Layout | Was das einmalige Flashen über USB übrig lässt |
| --- | --- |
| 4 MB (`esp32s3`) | alles: `nvs` und `knxcfg` liegen an denselben Adressen |
| 8 MB (`esp32s3_8mb`) | `nvs`. `knxcfg` lag bei `0x7F0000` und ist danach leer: **das Gerät muss in der ETS neu programmiert werden.** |

Solange das Image in den alten Slot passt, lässt sich diese Firmware auch ohne
neue Tabelle per OTA einspielen. Das Zertifikat liegt dann mit in `nvs`. Es ist
eine Übergangslösung: Beim nächsten Zuwachs passt das Image nicht mehr in das
alte 4-MB-Layout.

### Bewusst *nicht* gesetzte Build-Flags

| Flag | Warum nicht |
| --- | --- |
| `-DNCN5120` | Der LPC1115 emuliert einen TP-UART 2. Mit diesem Flag erwartet der Stack `U_Configure`, Marker-Mode, Baudratenwechsel auf 38400 und die NCN-Analogregister – nichts davon existiert. |
| `-DKNX_BAUDRATE` | Bleibt beim TP-UART-2-Standard 19200; die schnellere Rate handelt die Firmware selbst aus, siehe *Verdrahtung*. |

### Tunnelanzahl

`-DKNX_TUNNELING=10` entspricht ip4knx. Jede Tunnelverbindung braucht eine
eigene physikalische Adresse. Bis die ETS sie schreibt, nimmt die Firmware sie
von oben aus der eigenen Linie und lässt die eigene Adresse aus (`15.15.246` …
`15.15.255`), wie ETS und sb-projekt. Bekommt das Gerät eine neue Adresse,
wandert eine so vergebene Liste mit, wenn sie auf einer anderen Linie liegt oder
die neue Adresse enthält (Patch 33 und 36). Der Aufwand liegt
bei ~24 Byte RAM und 7 Byte Property-Daten je Tunnel – die praktische Grenze ist
der Adressbereich, nicht der ESP32.

Die Zahl gehört zur Produktdatenbank: Die ETS verwaltet genau so viele
Tunneladressen, wie die Applikation mit `AdditionalAddressesCount` ansagt. Sie
ist deshalb der einzige Teil der Geräteidentität, der im Image festliegt und
nicht im Dashboard umgestellt werden kann – eine Kennung, die mehr Adressen
verlangt als einkompiliert sind, weist das Gerät ab. Weniger wird angenommen
und gemeldet.

---

## Firmware auf den ESP32 bringen

### Über USB (Erstinbetriebnahme)

Board anschließen, Port prüfen, flashen:

```
pio device list
pio run -e esp32s3 -t upload
pio device monitor
```

PlatformIO wählt den Port selbst, wenn nur ein Gerät angeschlossen ist; sonst
`--upload-port COM5` bzw. `/dev/ttyUSB0` anhängen oder `upload_port` in
[platformio.ini](platformio.ini) setzen.

Bleibt der Chip stumm (`Failed to connect`), BOOT-Taste gedrückt halten,
EN/RST kurz drücken, BOOT loslassen. Am nativen USB-Anschluss meldet sich das
Board nach dem Flashen mit einer neuen Port-Nummer.

### Voreinstellungen mitgeben

Die [Werkstatt](#werkstatt-im-browser) schreibt auf Wunsch gleich mit, was sonst
erst am laufenden Gerät einzustellen ist: Hardware-Profil, Gerätename, WLAN,
Zugang zum Dashboard, Update-Adresse, Helligkeit und Herzschlag der LEDs. Das
Gerät ist dann nach dem ersten Start fertig im Netz, ohne offenen Access Point.

* Alles ist freiwillig. Was leer bleibt, behält auf dem Gerät seinen Wert. Auch
  ETS-Programmierung, Zertifikat und FDSK bleiben.
* **Nur Voreinstellungen** ändert ein Gerät, das diese Firmware schon hat, ohne
  sie neu zu schreiben. So kommt auch ein Gerät wieder ins Netz, dessen WLAN es
  nicht mehr gibt.
* Das Gerät prüft alles wie eine Eingabe im Dashboard. Die Seite zeigt, was es
  übernommen und was es mit welcher Begründung abgelehnt hat. Diese Rückmeldung
  kommt über den eigenen USB-Anschluss des ESP32-S3, an einem UART-Wandler
  bleibt sie aus.
* Ein Passwort für das Dashboard nimmt es nur an, wenn ein Taster die
  Werkeinstellungen auslöst, siehe
  [Ohne Rückweg kein Passwort](#ohne-rückweg-kein-passwort).

Die Voreinstellungen liegen in einer eigenen Partition und nie im Image. Das
Gerät löscht sie, bevor es sie übernimmt. In `~/.config/sbip/device.json` merkt
sich die Seite das zuletzt Eingetragene, ohne die Passwörter.

Das Hardware-Profil bearbeitet derselbe Dialog wie im Dashboard. Als Ausgangspunkt
dient eine Vorlage oder eine Datei, die das Dashboard gespeichert hat. Vorlagen
sind die Dateien in [profiles/](profiles/): Wer dort ein gespeichertes Profil
ablegt, hat es in der Auswahl.

### Manuell mit esptool

Nötig etwa zum Flashen ohne Toolchain oder für vorgefertigte Images. Es sind
**vier** Dateien – `boot_app0.bin` gehört dazu, sonst startet das Gerät nach
dem ersten OTA-Update in die falsche Partition:

```bash
# Linux/macOS
esptool.py --chip esp32s3 --port /dev/ttyUSB0 --baud 460800 \
  --before default-reset --after hard-reset \
  write-flash -z --flash-mode dio --flash-freq 80m --flash-size detect \
  0x0     .pio/build/esp32s3/bootloader.bin \
  0x8000  .pio/build/esp32s3/partitions.bin \
  0xe000  ~/.platformio/packages/framework-arduinoespressif32/tools/partitions/boot_app0.bin \
  0x10000 .pio/build/esp32s3/firmware.bin
```

```powershell
# Windows (PowerShell) - Backtick als Zeilenfortsetzung
$fw = "$env:USERPROFILE\.platformio\packages\framework-arduinoespressif32"
esptool.py --chip esp32s3 --port COM5 --baud 460800 `
  --before default-reset --after hard-reset `
  write-flash -z --flash-mode dio --flash-freq 80m --flash-size detect `
  0x0     .pio\build\esp32s3\bootloader.bin `
  0x8000  .pio\build\esp32s3\partitions.bin `
  0xe000  "$fw\tools\partitions\boot_app0.bin" `
  0x10000 .pio\build\esp32s3\firmware.bin
```

Liegt `esptool.py` nicht im Pfad, steckt es in der PlatformIO-Umgebung:
`~/.platformio/packages/tool-esptoolpy/esptool.py` – dann mit dem Python aus
`~/.platformio/penv` aufrufen.

Den exakten Aufruf zeigt `pio run -e esp32s3 -t upload -v`.

### Danach: nur noch `firmware.bin`

Ist das Gerät im Netz, läuft jedes weitere Update über das Dashboard oder die
REST-API – dann wird ausschließlich `firmware.bin` gebraucht, und der
Bootloader-Rollback fängt ein defektes Image auf. Siehe
[Firmware-Update und Integrität](#firmware-update-und-integrität).

---

## Inbetriebnahme

1. Flashen, ESP32 mit Strom versorgen.
2. Ohne gespeicherte oder [mitgegebene](#voreinstellungen-mitgeben) Zugangsdaten
   öffnet das Gerät sofort einen **offenen
   Access Point** `SB-IP AP xxxx`. Verbinden → Captive Portal erscheint
   (sonst `http://192.168.4.1`).
3. Netzwerk auswählen, Passwort eingeben, verbinden. Das Gerät startet neu.
4. Dashboard unter `https://sbip.local` oder der DHCP-Adresse. Der Browser warnt
   einmal vor dem Zertifikat, siehe *HTTPS*.
5. In der ETS als KNXnet/IP-Schnittstelle programmieren.

**Verborgene Netze.** Das Namensfeld ist ein Eingabefeld mit Vorschlagsliste,
kein reines Auswahlfeld. Ein Netz, das seinen Namen nicht aussendet, steht in
keiner Suche – tippen Sie ihn dort von Hand ein. Groß- und Kleinschreibung
zählt. Sonst ändert sich nichts: `WiFi.begin()` fragt aktiv nach dem Namen und
findet auch einen Zugangspunkt, der schweigt.

**AP erzwingen:** Taster halten, der auf *WLAN Grundeinstellung* zugeordnet
ist – in der Vorgabe der Boot-Taster, ab 2 s. Siehe *Taster und LEDs*.

---

## Improv-WLAN-Provisionierung

[Improv Wi-Fi](https://www.improv-wifi.com/) ist ein **offener Standard** von
ESPHome und Home Assistant, entwickelt und finanziert von Nabu Casa – keine
Eigenentwicklung des ip4knx-Autors. Übernommen unter anderem von WLED, Tasmota,
ESPHome und ESP Web Tools.

Prinzip: Der Browser überträgt die WLAN-Zugangsdaten direkt über die serielle
Verbindung (Web Serial API) oder über Bluetooth LE an das Gerät. Das umgeht die
bekannten Schwächen des Soft-AP-Verfahrens – Smartphones mögen Access Points
ohne Internetzugang nicht und wechseln oft eigenmächtig ins Mobilfunknetz
zurück.

Diese Firmware nutzt die **serielle** Variante. Solange sie nicht über Ethernet
läuft, nimmt sie Zugangsdaten von [improv-wifi.com](https://www.improv-wifi.com/)
oder aus ESP Web Tools entgegen. Der Captive-Portal-Weg bleibt parallel nutzbar.

Das Gerät probiert die Zugangsdaten sofort aus. Kommt die Verbindung zustande,
speichert es sie und startet neu, sonst kehrt es zum bisherigen WLAN zurück. Für
ein WLAN, das gerade nicht in Reichweite ist, gibt es die
[Voreinstellungen](#voreinstellungen-mitgeben).

Verwendet wird die Upstream-Bibliothek
[jnthas/Improv-WiFi-Library](https://github.com/jnthas/Improv-WiFi-Library).
ip4knx greift hier auf einen eigenen Fork zurück, weil dessen
`ImprovTypes::ChipFamily` um `CF_ESP32_C6` erweitert wurde. Da die Chip-Familie
nur der Anzeige im Browser dient, meldet sich der C6 hier schlicht als `ESP32` –
das spart die Fork-Abhängigkeit ohne funktionalen Nachteil.

Abschaltbar mit `-DDISABLE_IMPROV` (spart rund 9 KB Flash und 2 s Bootzeit).

### Gerätename

Enthält eine Anlage mehrere dieser Router, unterscheidet sie der Gerätename.
Er ist zugleich der **mDNS-Hostname** (`<name>.local`) und steht als zweite
Zeile im Protokoll. Erlaubt sind 1 bis 31 Zeichen aus `A-Z a-z 0-9 -`, nicht
mit Bindestrich beginnend oder endend – die Beschränkung kommt daher, dass
der Name als Hostname endet. Ohne eigene Angabe gilt `SBIP_MDNS_HOSTNAME`.

> Der Name im **KNXnet/IP-Discovery** ist ein anderer: Den schreibt die ETS
> beim Download in das Gerät, und zwar so, wie der Katalogeintrag der
> geladenen Produktdatenbank heißt. Solange nicht programmiert wurde, ist
> dort der Produktname der Firmware zu sehen. Der Gerätename hier ändert
> daran nichts. Angezeigt wird er als *Name in der ETS* und in der
> Kopfzeile.

### HTTPS

Dashboard und API gibt es nur verschlüsselt, auf Port 443. Port 80 leitet den
Browser dorthin um. Aufrufe von `/api/…` lehnt er mit 403 ab, statt sie
umzuleiten: Ein Skript hätte Passwort und Daten dann schon im Klartext
geschickt.

Ausgenommen ist der **Einrichtungs-Accesspoint**. Er bleibt bei HTTP, denn die
Anmeldeseite, die das Telefon von selbst öffnet, zeigt keine Seite mit
unbekanntem Zertifikat an. Das WLAN-Passwort geht dabei offen durch die Luft.

**Das Zertifikat** erzeugt das Gerät selbst, wenn es keines hat: beim ersten
Aufruf nach der Einrichtung, nach einem Werksreset und nach dem Update von einer
Firmware ohne HTTPS. Dieser eine Aufruf dauert eine halbe Sekunde länger.
Es gilt für den Gerätenamen, `<name>.local` und die IP-Adresse, 820 Tage lang;
mehr als 825 nehmen Apple-Geräte nicht an. Bei gestellter Uhr erneuert es sich
30 Tage vor dem Ablauf von selbst.

Neu erstellen lässt es sich unter *HTTPS-Zertifikat* im Dashboard, etwa nach
einem neuen Gerätenamen oder einer neuen Adresse. Schlüssel und Zertifikat
wechseln dabei beide.

**Die Warnung des Browsers** ist richtig: Für ein selbst erstelltes Zertifikat
bürgt niemand. Wer sichergehen will, vergleicht beim ersten Mal den
SHA-256-Fingerabdruck. Der Browser zeigt ihn in den Zertifikatsdetails, das
Gerät schreibt ihn beim Erzeugen ins Protokoll. Dauerhaft verschwindet die
Warnung, wenn das Zertifikat aus dem Dialog heruntergeladen und im Browser oder
Betriebssystem als vertrauenswürdig eingetragen wird.

Für Skripte:

```bash
curl -k -o sbip.pem https://sbip.local/api/tls/certificate.pem  # Fingerabdruck vergleichen
curl --cacert sbip.pem https://sbip.local/api/status
```

#### Eigenes Zertifikat

Ohne Warnung und ohne Import geht es mit einem Zertifikat, dessen Aussteller
der Browser schon kennt: von einer eigenen CA im Haus oder von einer
öffentlichen wie Let's Encrypt. Hochgeladen wird es im selben Dialog oder über
die API.

* **Format:** PEM, unverschlüsselt. Zertifikat, Zwischenzertifikate und privater
  Schlüssel, in einer Datei oder in mehreren, Reihenfolge egal.
* **Schlüssel:** EC mit P-256 oder P-384, oder RSA mit 2048 bis 4096 Bit. EC ist
  die bessere Wahl: Ein vollständiger Verbindungsaufbau kostet das Gerät mit
  P-256 rund 0,4 s, mit RSA 2048 0,7 s und mit RSA 4096 2 s. Solange warten alle
  anderen Verbindungen des Dashboards, KNX dagegen nicht.
* **Geprüft** wird vorher: ob Schlüssel und Kette zusammenpassen, ob es für
  Server gilt und nicht abgelaufen ist. Stimmt etwas nicht, nennt das Gerät den
  Grund und behält das bisherige.
* **Erneuert** wird es nicht vom Gerät. Eine Woche vor dem Ablauf warnen Dialog
  und Protokoll. „Neu erstellen“ entfernt es wieder.

**Let's Encrypt, ohne Internet am Gerät.** Ein Rechner im LAN holt das
Zertifikat und lädt es auf den Router. Nur dieser Rechner braucht Internet und
den Zugang zum DNS-Anbieter, und das Gerät muss von außen nicht erreichbar
sein. Voraussetzung ist eine eigene Domain, für `sbip.local` stellt keine
öffentliche CA etwas aus.

Mit [acme.sh](https://github.com/acmesh-official/acme.sh), das über hundert
DNS-Anbieter kennt (hier IONOS):

```bash
acme.sh --issue --server letsencrypt --dns dns_ionos -d knx.example.org --keylength ec-256
acme.sh --install-cert -d knx.example.org --ecc \
  --fullchain-file /etc/sbip/chain.pem --key-file /etc/sbip/key.pem \
  --reloadcmd /etc/sbip/upload.sh
```

`/etc/sbip/upload.sh` läuft danach nach jeder Erneuerung von selbst:

```bash
#!/bin/sh
curl --fail --digest -u admin:passwort \
  -F pem=@/etc/sbip/chain.pem -F pem=@/etc/sbip/key.pem \
  https://knx.example.org/api/tls/certificate
```

Ohne Zugangsschutz am Gerät entfallen `--digest` und `-u`. Beim ersten Mal
kennt `curl` das Zertifikat noch nicht: entweder im Dialog hochladen oder
einmalig `-k` ergänzen.

Der Name muss im LAN auf die Adresse des Geräts zeigen, am besten über den
eigenen Router oder DNS-Server. Zeigt ein öffentlicher DNS-Eintrag auf eine
private Adresse, blockieren das manche Router (bei der FRITZ!Box
*DNS-Rebind-Schutz*, dort als Ausnahme eintragen).

#### Technisches

Gesprochen wird TLS 1.2 mit AES-GCM; das selbst erstellte Zertifikat hat einen
P-256-Schlüssel. Zwölf Verbindungen sind zugleich möglich, weitere weist das
Gerät ab. Zahl, Dauer der Handshakes und Fehler
stehen in `/api/tls`.

> Der Schlüssel liegt unverschlüsselt im Flash, wie die KNX-Schlüssel auch.
> Siehe [SECURE.md](SECURE.md), *Schlüssel im Flash*.

### Zugangsschutz

Optional, standardmäßig aus. Ist ein Benutzername mit Passwort gesetzt,
verlangt **jede** Seite und jeder Endpunkt eine Anmeldung nach
**Digest**-Verfahren (`AsyncAuthenticationMiddleware`).

Die Verschlüsselung allein hält niemanden fern: Ohne Passwort bedient das Gerät
jeder, der es im Netz erreicht. **Ins Internet gehört es in keinem Fall**, auch
nicht mit Passwort. Von unterwegs führt der Weg über ein VPN.

Gespeichert wird nur der Digest-Hash über Benutzername, Realm und Passwort,
nicht das Passwort selbst. Der Realm ist Teil des Hashes – wird er geändert,
sind alle Passwörter ungültig.

Zwei Dinge sind ausgenommen:

* Der **Provisioning-Accesspoint**. Dort ist noch nichts eingerichtet, und
  eine Passwortabfrage vor der Einrichtungsseite ist der sicherste Weg, sich
  auszusperren.
* Ein **vergessenes Passwort** lässt sich nur über *Werkeinstellungen*
  zurücksetzen.

### Ohne Rückweg kein Passwort

Ein Passwort lässt sich deshalb **nur setzen, wenn ein Taster auf
*Werkeinstellungen* liegt** – siehe *Taster und LEDs*. Ohne einen solchen
Taster wäre die einzige Antwort auf ein vergessenes Passwort ein USB-Kabel und
`erase_flash`, und das ist kein Rettungsweg für ein Gerät im Verteiler.

Umgekehrt gilt dasselbe: Solange ein Passwort gesetzt ist, weist das
Hardware-Profil eine Änderung ab, die diesen Taster entfernen würde. Geprüft
wird das in `applyJson()`, nicht in `validate()` – ein bereits gespeichertes
Profil aus der Zeit vor dieser Regel muss weiterhin starten können.

Die Vorgabe enthält **keinen** solchen Taster. Wer ein Passwort setzen will,
legt ihn zuerst an – ein sehr langer Druck auf den vorhandenen Taster ist
dafür die naheliegende Wahl.

Ein separates API-Token gibt es bewusst nicht: Es könnte nichts, was das
Passwort nicht kann, und wäre ein zweiter Ort für Fehler.

### Öffentliche Adressen

Eine Portfreigabe im Internetrouter genügt, und das Gerät steht im Internet.
Die meisten Router lassen dabei die Absenderadresse stehen. Eine öffentliche
Absenderadresse heißt also, dass genau das passiert ist. Deshalb weist das
Gerät sie ab Werk ab, auf allen Wegen ([src/net_guard.cpp](src/net_guard.cpp)):

| Dienst | Was passiert |
|---|---|
| Dashboard und API, Port 80 und 443 | Verbindung zurückgesetzt, noch vor dem TLS-Handshake |
| KNXnet/IP über TCP, Port 3671 | Verbindung geschlossen, bevor ein Rahmen gelesen wird |
| KNXnet/IP über UDP, Port 3671 | Paket verworfen, der KNX-Stack sieht es nicht |

Durch kommen immer:

* private Netze: `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`,
  `169.254.0.0/16`
* `100.64.0.0/10`, das VPNs wie Tailscale benutzen
* das eigene Subnetz des Geräts, auch wenn es aus öffentlichen Adressen besteht

Was das Gerät selbst abruft, NTP und Online-Update, betrifft die Sperre nicht.

Die Karte *Netzwerk* zeigt, wie viele abgewiesen wurden und wer zuletzt. Steht
dort etwas, gehört die Portfreigabe im Internetrouter gelöscht. Das Protokoll
meldet den ersten Versuch und danach höchstens einen alle zehn Minuten.

**Abschalten** lässt sie sich in derselben Karte, ohne Neustart. Nötig ist das
nur in Netzen, die intern öffentliche Adressen über mehrere Subnetze benutzen.
Wer dort ausgesperrt ist, erreicht das Gerät weiterhin aus dessen eigenem
Subnetz. Wieder einschalten kann die Sperre nur, wer selbst durchkommt.

> **Eine Firewall ist das nicht.** Setzt der Internetrouter bei der Freigabe
> seine eigene Adresse als Absender ein, sieht das Gerät eine private und lässt
> sie durch. Von unterwegs führt der Weg deshalb weiter über ein VPN.

---

## REST-API

Nur über HTTPS, siehe *HTTPS*. Im Einrichtungs-Accesspoint über HTTP.

| Methode | Pfad | Wirkung |
| --- | --- | --- |
| GET | `/api/status` | vollständiges Statusdokument |
| GET | `/api/wifi/scan[?start=1]` | asynchroner Netzwerk-Scan |
| POST | `/api/wifi/connect` | `ssid`, `password` → speichern + Neustart |
| POST | `/api/wifi/ap_mode` | Zugangsdaten löschen, AP starten |
| POST | `/api/wifi/fallback` | `enabled=1\|0` → WLAN-Ersatzverbindung |
| POST | `/api/net/guard` | `enabled=1\|0` → [öffentliche Adressen abweisen](#öffentliche-adressen) |
| POST | `/api/name` | `name=` → Geräte- und mDNS-Name |
| POST | `/api/progmode` | `state=on\|off\|toggle` |
| POST | `/api/knx/ets_access` | `tp=`, `tunnel=`, `routing=` je `1\|0` → ETS-Zugriff pro Weg |
| POST | `/api/knx/ets_unlock` | `state=on\|off` → alle Wege auf Zeit öffnen oder das beenden |
| GET | `/api/knx/secure/certificate` | Seriennummer, FDSK und Gerätezertifikat; 409, sobald die ETS einen Tool-Key gesetzt hat |
| POST | `/api/knx/secure/reset` | KNX Secure in den Auslieferungszustand, Neustart |
| POST | `/api/knx/tcp` | `tcp=1\|0` → KNXnet/IP über TCP, wirkt nach Neustart |
| GET | `/api/hwconfig` | aktives, gespeichertes und Image-Profil |
| POST | `/api/hwconfig` | JSON-Profil speichern (Teilfelder erlaubt) |
| POST | `/api/hwconfig/reset` | gespeichertes Profil verwerfen |
| GET | `/api/knx/identity` | aktive, gespeicherte und Image-Kennung |
| POST | `/api/knx/identity` | JSON-Kennung speichern (Teilfelder erlaubt) |
| POST | `/api/knx/identity/reset` | gespeicherte Kennung verwerfen |
| GET | `/api/knx/objects` | Interfaceobjekte und ihre Properties, für die knxprod-Prüfung |
| POST | `/api/peaks/reset` | `scope=bus\|cpu\|all` → Spitzenwertmarker löschen |
| POST | `/api/hours/reset` | Betriebsstunden und Startzähler auf null |
| POST | `/api/led/heartbeat` | `enabled=1\|0` → Herzschlag schalten |
| POST | `/api/led/brightness` | `percent=1..100` → Helligkeit aller LEDs |
| GET | `/api/partitions` | Partitionstabelle des Flash |
| GET | `/api/log` | Protokollpuffer als Text, `?bytes=` |
| POST | `/api/log/clear` | Protokollpuffer leeren |
| GET | `/api/log/reset` | was den letzten Neustart überdauert hat |
| POST | `/api/log/keep` | `enabled=1\|0` → RTC-Mitschrift |
| GET | `/api/monitor` | Zustand des Busmonitors |
| POST | `/api/monitor/start` | `sides=tp,ip`, `trigger_mode=now\|ga\|repeat\|secure`, `trigger=`, `pre=`, `post=`, `stop_full=1\|0` |
| POST | `/api/monitor/stop` | Aufzeichnung anhalten |
| POST | `/api/monitor/clear` | Ring leeren |
| GET | `/api/monitor/frames` | Ausschnitt, `?from=` und `?max=` |
| POST | `/api/auth` | `user=`, `password=` → Zugangsschutz |
| GET | `/api/tls` | Zertifikat, Gültigkeit, Fingerabdruck, Zähler der Verbindungen |
| GET | `/api/tls/certificate.pem` | das Zertifikat mit seiner Kette, ohne Schlüssel |
| POST | `/api/tls/renew` | Schlüssel und Zertifikat neu erzeugen, ein eigenes entfernen |
| POST | `/api/tls/certificate` | Multipart, PEM-Dateien mit Kette und Schlüssel → eigenes Zertifikat |
| POST | `/api/reboot` | Neustart auslösen |
| POST | `/api/factory` | **gesamte NVS-Partition und das Zertifikat löschen** und neu starten |
| GET | `/api/time` | Zustand und Konfiguration des Zeitservers |
| POST | `/api/time/config` | Konfiguration schreiben (Teilfelder erlaubt) |
| POST | `/api/time/set` | `epoch` (UTC-Sekunden) → Uhr stellen |
| POST | `/api/time/send` | Zeittelegramme sofort senden |
| POST | `/api/time/storage` | `enabled=1\|0` → [Lagermodus](#lagermodus) der RTC; 409 ohne RTC |
| POST | `/api/ota` | Multipart `firmware`, optional Header `X-SHA256`; 422 ohne gültige Signatur, außer mit `X-Allow-Unsigned: 1` |
| GET | `/api/update/check` | Manifest prüfen (asynchron) |
| POST | `/api/update/install` | Online-Update installieren |
| GET | `/api/update/status` | Fortschritt des Updates |
| GET | `/api/lpc` | Zustand des SB-Interface und des laufenden Auftrags |
| POST | `/api/lpc/probe` | LPC erkennen (asynchron) |
| POST | `/api/lpc/upload` | Multipart `firmware`, Intel-Hex oder Binär |
| POST | `/api/lpc/fetch` | Datei aus dem Manifest holen und prüfen |
| POST | `/api/lpc/write` | die hochgeladene Datei schreiben (asynchron) |
| POST | `/api/lpc/run` | LPC ins Anwendungsprogramm zurücksetzen |

Alle `POST`-Endpunkte sind Origin-geprüft und im AP-Modus gesperrt (Ausnahme:
`/api/wifi/connect`, sonst wäre keine Einrichtung möglich).

Uploads (`/api/ota`, `/api/lpc/upload`, `/api/tls/certificate`) laufen
einzeln. Ein zweiter zur selben Zeit bekommt 409, ein abgebrochener wird
verworfen.

### Was die Endpunkte annehmen

Jeder Wert, der in einen Puffer fester Größe, in eine Umgebungsvariable oder
ins Protokoll wandert, wird vorher geprüft – nicht nur abgeschnitten:

| Feld | Regel | Bei Verstoß |
|---|---|---|
| `name` (Gerätename) | 1–31 Zeichen `A-Z a-z 0-9 -` | 400 |
| `user` (Zugangsschutz) | ≤ 31 Zeichen, druckbares ASCII, kein `:` | 400 |
| `password` | 8…128 Zeichen | 400 |
| `tz` | druckbares ASCII, 1…`sizeof(tz)-1` | 400 |
| `ntp_server` | druckbares ASCII, 1…`sizeof(ntpServer)-1` | 400 |
| `interval_min` | auf 1…10080 geklemmt | stillschweigend geklemmt |
| `epoch` | Plausibilitätsfenster im `TimeService` | 400 |
| `percent` (LED) | 1…100 | 400 |
| `bytes` (`/api/log`) | auf die Ringgröße geklemmt | geklemmt |
| Profilnamen (JSON) | `A-Z a-z 0-9 _ -`, Länge `HW_NAME_MAX` | Profil abgewiesen |
| Dateinamen aus Multipart | nur fürs Protokoll, dort auf druckbares ASCII gefiltert | – |

**Warum druckbares ASCII und nicht nur Kürzen:** `tz` landet in
`setenv()`/`tzset()`, `ntp_server` beim Resolver, und beide stehen zugleich im
Protokoll. Ein CR oder LF darin ließe einen Aufrufer eigene Protokollzeilen
fälschen – der billigste Weg, eine Spur zu verwischen.

---

## Zeitserver

Verteilt Datum und Uhrzeit auf dem Bus. Konfiguration vollständig über das
Dashboard, kein ETS nötig.

### Datenpunkttypen

| DPT | Länge | Inhalt |
|---|---|---|
| 19.001 | 8 Byte | Datum + Uhrzeit + Statusflags |
| 10.001 | 3 Byte | Uhrzeit + Wochentag |
| 11.001 | 3 Byte | Datum |

Alle drei sind unabhängig konfigurierbar (leere Gruppenadresse = aus). Viele
ältere Geräte verstehen nur 10.001/11.001 – deshalb parallel betreibbar.

### Zeitquellen

| Quelle | Genauigkeit | Priorität |
|---|---|---|
| NTP | ~ms, driftfrei | höchste, sobald erreichbar |
| RV-3028-C7 | ±1 ppm ≈ ±30 s/Jahr | zweite, läuft ohne Netz |
| Browser | ~1 s | manuell |
| Manuelle Eingabe | Eingabegenauigkeit | manuell |
| Übernommen | Drift seit dem letzten echten Abgleich | nur als Zwischenzustand |

Ohne Internetzugang – der Regelfall in einem abgeschotteten KNX-IP-Netz – NTP
abschalten und die Zeit per Browser oder manuell setzen. Mit bestücktem
RV-3028 überlebt sie den nächsten Stromausfall; ohne RTC muss sie nach jedem
Neustart neu gesetzt werden.

### „Übernommen“ – warum nach einem Neustart eine Zeit dasteht

Ein **Software**-Neustart löscht die Systemuhr nicht. `esp_timer` hält seinen
Startversatz im RTC-Slow-Speicher, also läuft `time()` nach einem Watchdog,
einer Panik oder `ESP.restart()` einfach weiter – ohne bestückte RTC und vor
der ersten NTP-Antwort. Das Protokoll stempelt seine Zeilen dann mit einer
Uhrzeit statt mit `+HH:MM:SS`, weil die Uhr eben nicht ungültig ist.

Das Dashboard weist diesen Zustand als eigene Quelle mit **gelbem** Punkt aus.
Die Alternativen wären beide schlechter: „nicht gesetzt“ neben einer
plausiblen Uhrzeit anzuzeigen, oder den Wert wegzuwerfen und damit eine
Information zu vernichten, die im Zweifel auf Sekunden stimmt. Nach einem
**Kaltstart** oder nach dem Flashen über esptool ist der Versatz weg und die
Uhr steht wieder auf „nicht gesetzt“.

### Die Zeitzone muss vor der ersten Logzeile stehen

`LogBuffer::makeStamp()` stempelt mit `localtime_r()`, also mit **Ortszeit**.
Solange `setenv("TZ", …)` und `tzset()` nicht gelaufen sind, gilt UTC – und in
dem Moment, in dem sie laufen, springt das Protokoll um den vollen Versatz
nach vorn. In Mitteleuropa sind das zwei Stunden mitten in der Startsequenz.

Deshalb ist `applyTimezone()` von `begin()` getrennt und steht in `setup()`
direkt hinter `hwConfig.begin()`: NVS ist dann oben, aber noch nichts hat eine
gestempelte Zeile geschrieben. `begin()` ruft dieselbe Funktion später noch
einmal auf, wenn die übrige Konfiguration an der Reihe ist.

### Zeitzone einstellen

Die Firmware speichert eine **POSIX-TZ-Regel**, weil die C-Bibliothek des
ESP32 nur diese versteht – eine Zonendatenbank wie `Europe/Berlin` gibt es
dort nicht. Das Dashboard bietet dazu eine Auswahlliste; wer eine Zone
braucht, die nicht darin steht, wählt *eigene Angabe* und trägt die Regel
selbst ein.

Die Regel hat vier Teile:

```
CET-1CEST,M3.5.0,M10.5.0/3
│   ││   │ │     │
│   ││   │ │     └─ Ende:    letzter Sonntag im Oktober, 3 Uhr
│   ││   │ └─────── Beginn:  letzter Sonntag im März
│   │└───┴───────── Kürzel der Sommerzeit
│   └────────────── Versatz der Normalzeit
└────────────────── Kürzel der Normalzeit
```

**Das Vorzeichen ist umgekehrt.** `CET-1` bedeutet UTC+1, nicht UTC−1: der
Wert nennt, was zur Ortszeit addiert UTC ergibt. `M3.5.0` liest sich als
Monat 3, Woche 5, Tag 0 – Woche 5 heißt „die letzte“, Tag 0 heißt Sonntag.
Ohne `/3` gilt 2 Uhr Ortszeit.

### Warum die RTC auch im laufenden Betrieb gebraucht wird

Die ESP32-Systemuhr hängt im Normalbetrieb am APB-Takt, spezifiziert mit
**±10 ppm** – rund **26 s pro Monat**. Für einen Zeitserver ist das zu viel.
Der RV-3028-C7 ist temperaturkompensiert und liegt bei ±1 ppm, also etwa
30 s pro Jahr.

Daraus ergibt sich eine wechselseitige Nachführung:

| Situation | Richtung | Intervall |
|---|---|---|
| NTP synchron | System → RTC | 1 h und bei jedem Sync |
| Kein NTP, RTC vorhanden | RTC → System | 15 min |
| Zeit manuell gesetzt | System → RTC | sofort |

Beim Zurückholen wird nur gestellt, wenn die Abweichung über einer Sekunde
liegt – sonst käme sich das ständige `settimeofday()` mit dem SNTP-Client ins
Gehege.

**Erkennung:** Die RTC wird beim Start gesucht und, falls nicht gefunden, alle
30 s erneut – ein nachträglich gestecktes Modul wird also ohne Neustart
übernommen.

### NTP-Server: manuell oder per DHCP

Beide Wege sind im Dashboard wählbar. Bei aktiviertem DHCP-Bezug landet der
vom Server gelieferte Eintrag in Slot 0, der konfigurierte bleibt als Fallback
in Slot 1.

> **Einschränkung:** DHCP-Option 42 erreicht die Firmware nur, wenn der
> lwIP-Build mit `CONFIG_LWIP_DHCP_GET_NTP_SRV` übersetzt wurde. Die
> vorkompilierten Arduino-ESP32-Bibliotheken haben das **abgeschaltet**.
> Der Code prüft das zur Übersetzungszeit (`#if LWIP_DHCP_GET_NTP_SRV`),
> gibt sonst einen Hinweis auf der seriellen Konsole aus und nutzt den
> konfigurierten Server. Welcher Server tatsächlich aktiv ist, zeigt das
> Dashboard – mit dem Zusatz `(DHCP)`, wenn der Bezug wirklich greift.
>
> Wer die Funktion braucht, muss gegen ESP-IDF mit gesetzter Option bauen.

### RV-3028-C7 (optional)

I2C, feste Adresse `0x52`. Pins und Ein/Aus über das Hardware-Profil im
Dashboard; `-DSBIP_I2C_SDA_PIN` / `-DSBIP_I2C_SCL_PIN` / `-DSBIP_I2C_ENABLED`
legen nur die Vorgabe fest.

Zwei Punkte, die in der Praxis Ärger machen:

* **Backup-Umschaltung ist ab Werk deaktiviert.** Ohne Aktivierung tut eine
  bestückte Batterie oder ein Goldcap gar nichts – der Baustein bleibt bei
  VDD-Verlust einfach stehen. [src/rv3028.cpp](src/rv3028.cpp) setzt bei jedem
  Start `BSM` im Konfigurationsregister auf `11b` (Level Switching): Die
  Pufferspannung folgt hier VDD, und genau damit kommt das direkte Umschalten
  nicht zurecht. Geschrieben wird bewusst nur der RAM-Spiegel, nicht das
  EEPROM – der Spiegel hängt an der gepufferten Versorgung und überlebt genau
  den Fall, um den es geht, ohne EEPROM-Verschleiß. Dazu gehört `EERD`: Solange
  die automatische Auffrischung läuft, kann der Baustein den Spiegel wieder mit
  dem EEPROM-Inhalt überschreiben und beide Einstellungen still zurücknehmen.
  Der Treiber liest das Register nach dem Schreiben zurück; stimmt es nicht,
  sagt das Protokoll es beim Start statt erst beim nächsten Stromausfall.
* **Das PORF-Bit** meldet, ob die Zeit einen Spannungsverlust überstanden hat.
  Der Treiber liefert nur dann eine Zeit, wenn sie vertrauenswürdig ist –
  statt stillschweigend das Jahr 2000 auszugeben.

#### Puffer laden

Der Trickle-Charger legt VDD auf den Pufferanschluss – über einen der
Widerstände **im RV-3028**, wählbar zwischen 3, 5, 9 und 15 kΩ. Auf der
Platine ist dafür nichts zu bestücken. Er ist standardmäßig **aus** und
gehört ins Hardware-Profil, nicht in die Zeitserver-Einstellungen: Ob geladen
werden darf, hängt allein daran, was am Pufferanschluss sitzt.

| Puffer | Einstellung |
| --- | --- |
| Super-Cap / Goldcap | 3 kΩ (schnellstes Nachladen) bis 15 kΩ |
| Akku, z. B. LIR2032 | passend zum Datenblatt der Zelle |
| Primärzelle, z. B. CR2032 | **aus** |
| kein Puffer bestückt | aus |

Eine nicht wiederaufladbare Zelle darf keinen Ladestrom sehen – sie kann
auslaufen oder bersten. Deshalb fragt das Dashboard beim Einschalten zurück:
im Bearbeiten-Dialog, sobald ein Widerstand gewählt wird, und ebenso bei
*JSON laden*, wenn die Datei eine Ladung mitbringt – die Platine, für die ein
Profil geschrieben wurde, muss nicht die sein, auf der es landet. Wer dort
ablehnt, bekommt das ganze Profil, nur ohne Ladung. `0` ist der Vorgabewert,
und angenommen werden nur die vier Werte, die der Baustein wirklich kennt; alles andere wird abgelehnt statt auf den nächsten
Widerstand gerundet. Für eine Platine, die den Puffer immer trägt, setzt
`-DSBIP_RTC_CHARGE_OHMS=3000` die Vorgabe schon im Image. Das Protokoll nennt
beim Start, was gilt:

```
RTC: RV-3028-C7 found, backup switchover on, charging 3 kOhm
```

#### Lagermodus

Ohne Strom läuft die RTC aus ihrem Puffer weiter und zieht dabei typisch
115 nA. Im Betrieb ist das gewollt, im Regal leert es nur den Puffer. Einem
Lithium-Ionen-Kondensator schadet das sogar: Unter etwa 2,5 V nimmt er dauerhaft
Schaden, der RV-3028 läuft aber auch darunter noch weiter.

*Lagermodus* in der Karte *Zeitserver* schaltet dafür die Umschaltung auf den
Puffer (`BSM = 00`) und das Laden ab. Fällt danach VDD weg, bleibt die Uhr
stehen, und der Baustein zieht laut Datenblatt keinen Strom mehr aus dem
Puffer. So geht es:

1. Das Gerät am Strom lassen, bis der Puffer voll ist. Das kann dauern: 15 F
   über 3 kΩ in der RTC und 10 kΩ auf der Platine ergeben eine Zeitkonstante
   von gut zwei Tagen.
2. *Lagermodus* wählen und warten, bis die Zeile *RTC* ihn bestätigt.
3. Das Gerät ausschalten.

**Jeder Start beendet den Lagermodus**, auch ein Neustart. Ein Gerät, das aus
dem Lager kommt, puffert seine Uhr also wieder, ohne dass jemand daran denken
muss. Wer es zwischendurch nur kurz einschaltet, muss den Lagermodus danach
erneut wählen.

Die Uhrzeit ist nach dem Lagern weg, bis NTP oder jemand von Hand sie setzt.
Die Betriebsstunden im RAM der RTC wandern beim Einschalten des Lagermodus ins
NVS und bleiben erhalten. Die Selbstentladung des Puffers hält der Lagermodus
nicht auf, nach langer Lagerung gehört das Gerät also wieder an den Strom.

### Statusflags in DPT 19.001

Das Bit **CLQ** (Oktett 7, Bit 7) sagt aus, ob die Uhr extern synchronisiert
ist. Manche Geräte verwerfen Telegramme mit gelöschtem CLQ. Hier wird es
gesetzt, wenn NTP synchronisiert ist – und sonst eben nicht. Bei manuell
gesetzter Zeit bleibt es also bewusst auf 0.

Das Sommerzeit-Bit **SUTI** folgt der POSIX-TZ-Regel
(`CET-1CEST,M3.5.0,M10.5.0/3` für Mitteleuropa). Die Umstellung wird nicht
selbst berechnet.

### Gruppentelegramme ohne Gruppenobjekte

Ein Koppler der Maske 091A hat keine Kommunikationsobjekte – der übliche Weg
über die Applikationsschicht existiert nicht. `KnxLink::sendGroupValue()`
übergibt den Frame deshalb direkt an beide Data-Link-Layer:

* **TP-Layer** → TP1-Medium *und* alle offenen Tunnel
* **IP-Layer** → Routing-Multicast

Bewusst **nicht** über `dataRequestFromTunnel()`: Der Weg läuft durch
`frameReceived()`, das bei einer Quelladresse gleich der eigenen sofort
`individualAddressDuplication()` setzt – genau der Fall beim Eigensenden.

---

## Firmware-Update und Integrität

### SHA-256 statt MD5

MD5 ist seit 2004 nicht mehr kollisionsresistent und für Integritätszwecke
überholt. Verwendet wird deshalb **SHA-256**, berechnet über
[src/fw_hash.cpp](src/fw_hash.cpp) mit mbedtls.

Der ESP32 hat einen **SHA-Hardwarebeschleuniger** (SHA-1/224/256/384/512).
mbedtls nutzt ihn automatisch, sofern `CONFIG_MBEDTLS_HARDWARE_SHA` gesetzt ist
– in den Standard-Arduino-Builds der Fall. Das Hashen fällt neben dem
Flash-Schreiben nicht ins Gewicht.

Warum nicht `Update::setMD5()`? Arduinos `Update`-Klasse kennt ausschließlich
MD5. Der Digest wird daher parallel zum Schreiben selbst gebildet und
**vor** `Update.end()` geprüft – erst dieser Aufruf schaltet die
Boot-Partition um. Bei Abweichung folgt `Update.abort()`, die laufende
Firmware bleibt unangetastet.

| Weg | Header / Feld | Verhalten |
|---|---|---|
| Datei-Upload | `X-SHA256` | 64 Hex-Zeichen, bevorzugt |
| Datei-Upload | `X-MD5` | Legacy, nur falls kein SHA-256 |
| Online-Update | `sha256` im Manifest | **Pflicht**, sonst wird abgelehnt |

Prüfsumme erzeugen:

```
sha256sum .pio/build/esp32s3/firmware.bin       # Linux/macOS
Get-FileHash firmware.bin -Algorithm SHA256     # PowerShell
```

Das Dashboard berechnet den Hash beim Hochladen selbst. Der Browser stellt
`crypto.subtle` dafür nur über HTTPS bereit. Im Einrichtungs-Accesspoint fehlt
die Funktion, dort sind Uploads aber ohnehin gesperrt.

### Signatur

Die Prüfsumme sichert gegen **Übertragungsfehler und abgeschnittene Uploads**,
aber nicht gegen einen Angreifer: Wer die Datei austauschen kann, ändert die
Prüfsumme gleich mit. Dagegen steht die Signatur, die
[scripts/release.py](scripts/release.py) an jedes Image hängt: ECDSA über P-256
aus einer Schlüsseldatei oder RSA-2048 von einer Smartcard, beide über SHA-256.
Das Gerät prüft sie mit den öffentlichen Schlüsseln aus
[include/firmware_keys.h](include/firmware_keys.h), ebenfalls **vor**
`Update.end()`. Eine Signatur mit einem [gesperrten
Schlüssel](#einen-schlüssel-sperren) gilt als falsch.

| Weg | Ohne oder mit falscher Signatur |
|---|---|
| Online-Update | wird abgelehnt |
| Datei-Upload im Dashboard | wird erst nach einer Warnung installiert |
| Datei-Upload über die REST-API | `422`, angenommen nur mit dem Header `X-Allow-Unsigned: 1` |
| USB | keine Prüfung |

Online gibt es keine Ausnahme, denn dort schaut niemand auf die Datei. Beim
Upload bleibt sie möglich: für selbst gebaute Images und für den Fall, dass der
Schlüssel verloren geht.

```
curl -k -H "X-Allow-Unsigned: 1" -F firmware=@.pio/build/esp32s3/firmware.bin \
     https://sbip.local/api/ota
```

> Geprüft wird, wenn das Image fertig geschrieben ist. Auch ein abgelehntes
> überschreibt deshalb den Slot, der gerade nicht läuft. Das Dashboard zeigt ihn
> danach als *leer*, und zurückwechseln geht erst nach dem nächsten Update
> wieder.

Der Anhang ist 280 Byte lang und steht hinter dem Image: `SBIPSIG1`, die Version
und die Signatur über alles davor, siehe [src/fw_trailer.h](src/fw_trailer.h).
Die Version ist mit signiert, weil das Manifest es nicht ist. Sonst ließe sich
ein altes Release mit einer bekannten Lücke als neues anbieten. Online nimmt
das Gerät nur, was nach seiner eigenen, signierten Angabe neuer ist.

**Was offen bleibt:** Die Prüfung schützt den Weg der Firmware zum Gerät, nicht
das Gerät selbst. Wer die USB-Buchse erreicht, kann beliebige Firmware
aufspielen. Dagegen hilft nur **ESP32 Secure Boot v2**, das über eFuses
**unwiderruflich** aktiviert wird; ein Fehler beim Einrichten macht das Gerät
dauerhaft unbrauchbar. Hier ist es deshalb nicht umgesetzt. Auch die Firmware
für das SB-Interface ist nicht signiert, dort bleibt es bei der Prüfsumme.

### Zwischen den beiden Slots wechseln

Im Dashboard unter *System → Partitionstabelle* steht neben jedem Slot, welche
Firmware darin liegt und in welchem **OTA-Zustand** er ist. *Umschalten* setzt
die Startpartition und startet neu.

Der Bootloader hat den Rollback aktiviert (`CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE`),
und das hat eine Falle, die man kennen muss:

| Zustand | Bedeutung |
| --- | --- |
| `geprüft` | Der Slot ist freigegeben. |
| `auf Bewährung` | Läuft gerade zur Probe. **Ein Reset jetzt verwirft ihn.** |
| `ungültig`, `abgebrochen` | Vom Bootloader dauerhaft gesperrt. |

Nach einem Wechsel startet der neue Slot in *auf Bewährung*. Kommt in dieser
Zeit ein Reset, bevor die Firmware sich freigegeben hat, schaltet der
Bootloader zurück und markiert den Slot als **ungültig** – ab dann lässt er
sich nicht mehr anwählen, obwohl das Abbild unversehrt im Flash liegt. Genau
das sieht wie „Umschalten bewirkt nichts" aus.

Deshalb gibt die Firmware sich nach einem **bewusst gewählten** Wechsel sofort
frei statt nach den 30 Sekunden, die für ein frisches OTA-Image gelten: Der
Slot lief hier schon einmal, es gibt nichts zu beweisen. Der Merker dafür
liegt in NVS und überlebt genau einen Neustart.

Ein bereits gesperrter Slot lässt sich nur durch einen neuen Upload
zurückholen; der Knopf ist dann abgeschaltet und nennt den Grund.

---

## Konfiguration über die ETS

**Kurz: für den Betrieb als Schnittstelle braucht es keine
Produktdatenbank.** Wer das Gerät als Koppler ins Projekt aufnehmen will,
braucht eine – welche, entscheidet die Geräteidentität, und die lässt sich im
Dashboard einstellen oder aus einer knxprod einlesen, siehe unten.

Was **ohne** Produktdatenbank funktioniert, weil es über Standard-Properties
läuft:

* Physikalische Adresse des Interfaces vergeben
* Zusätzliche Tunnel-Adressen setzen (ETS: *Bus → Schnittstellen*, geht über
  `PID_ADDITIONAL_INDIVIDUAL_ADDRESSES`)
* Als Schnittstelle für Inbetriebnahme und Diagnose verwenden

### Adressen vergeben, ohne Gerät im Projekt

Zuständig ist der **Verbindungsmanager**, erreichbar über das Aufklappmenü in
der **Hauptsymbolleiste**. Nicht über ein Panel, nicht über die Statuszeile –
und die Menüleiste erscheint erst, wenn ein Projekt geöffnet ist.

1. Aufklappmenü öffnen. In der Mitte stehen die gefundenen Schnittstellen; das
   Interface meldet sich per Multicast selbst an.
2. Auf das **Zahnradsymbol** neben dem Eintrag klicken.
3. Rechts erscheinen die Eigenschaften.

Dort gibt es zwei Adressfelder:

| Feld | Bedeutung |
| --- | --- |
| *Host Individual Address* | Adresse des Geräts selbst – nur Anzeige |
| *Individual Address* | Adresse der genutzten Tunnelverbindung |

Das zweite Feld ist editierbar, solange das Gerät mit der Produktdatenbank
ohne Secure betrieben wird; mit der Secure-Fassung (siehe [KNX
Secure](#knx-secure)) vergibt die ETS die Tunneladressen im Projekt. Genau dieses
Feld schreibt in `PID_ADDITIONAL_INDIVIDUAL_ADDRESSES`. Empfehlung der
KNX-Doku: Bereich und Linie an den Einbauort anpassen, als Gerätenummer eine
im Projekt unbenutzte wählen – typischerweise 255.

Ein roter Punkt neben dem Symbol zeigt an, dass die Schnittstelle im
Programmiermodus ist (Aktualisierung etwa alle 3 s). Praktisch, um den
Dashboard-Knopf gegenzuprüfen.

Zwei Dinge gehen dort **nicht**:

* Die Geräteadresse (*Host Individual Address*) ändern – das setzt einen
  Projekteintrag und damit eine Produktdatenbank voraus.
* Ein Dummy-Gerät als Ersatz nehmen – die ETS lädt in ein Dummy grundsätzlich
  nichts. Es taugt nur als Platzhalter in der Topologie, damit die Adresse
  nicht ein zweites Mal vergeben wird.

Der Diagnose-Dialog *Physikalische Adressen* vergibt ebenfalls keine Adressen.
Er findet nur Geräte im Programmiermodus, prüft die Erreichbarkeit einer
Adresse und scannt Linien.

Auf die Reihenfolge achten: Der Stack leitet die Tunnel-Adressen beim ersten
Verbindungsaufbau **einmalig** aus der Geräteadresse ab und legt sie in
`PID_ADDITIONAL_INDIVIDUAL_ADDRESSES` ab (`ip_data_link_layer.cpp`). War das
Gerät dabei noch unprogrammiert, bleiben dort dauerhaft `15.15.x` stehen; eine
spätere Programmierung zieht nicht nach. Die Adressen im Verbindungsmanager
explizit zu vergeben löst das unabhängig von der Geräteadresse und überlebt
jede Neuprogrammierung. Notfalls hilft *KNX zurücksetzen* im Dashboard.

Was ein knxprod bräuchte: Filtertabelle, Routing-Parameter des Kopplers und
sämtliche anwendungsspezifischen Einstellungen – hier also Zeitserver und
Gruppenadressen.

### Ohne knxprod kein Routing

Das ist keine Feinheit, sondern die Grenze zwischen Schnittstelle und Koppler.
`RouterObject::isGroupAddressInFilterTable()` beginnt mit

```cpp
if (loadState() != LS_LOADED)
    return false;
```

und der Ladezustand wird nur durch einen vollständigen ETS-Download gesetzt.
Ohne Produktdatenbank verwirft der Koppler daher **jedes** Gruppentelegramm
zwischen TP1 und IP-Multicast, obwohl `-DKNX_ROUTING` einkompiliert ist. Die
Kopplerparameter `PID_MAIN_LCCONFIG` und `PID_SUB_LCCONFIG` sind ebenfalls
reine Download-Inhalte.

Tunneling ist davon nicht betroffen und funktioniert unprogrammiert.

### Adresse per Seriennummer statt Programmiertaster

Die physikalische Adresse lässt sich auch ohne Programmiermodus vergeben –
über `A_IndividualAddress_SerialNumber_Write`, adressiert an die
Seriennummer statt an „wer gerade im Programmiermodus ist". Praktisch, wenn
das Gerät eingebaut ist und der Taster nicht erreichbar.

Die Nummer steht im Dashboard auf der Karte *Status* unter
**Seriennummer (KNX)**, in der Schreibweise der ETS, z. B. `00FA:1A2B3C4D`.
SB-Project nimmt sie so, wie sie dasteht (*Seriennummer, 6 Byte hex* – der
Doppelpunkt wird ignoriert).

Sie besteht aus zwei Teilen:

| Oktette | Herkunft |
| --- | --- |
| 1–2 | Hersteller der Geräteidentität, Vorgabe `00FA` |
| 3–6 | aus der eFuse-MAC des ESP32 – je Chip verschieden, übersteht Werkseinstellungen und Firmware-Updates |

Der erste Teil folgt also der knxprod: Wer eine für einen anderen Hersteller
einliest, bekommt eine andere Seriennummer – aber erst mit dem Neustart, der
die Identität aktiviert. Bis dahin antwortet das Gerät noch unter der alten,
und genau die steht auch da; die kommende daneben als *(nach Neustart: …)*.

Eine so gesetzte Adresse schreibt die Firmware selbst ins Flash, sobald sie
zehn Sekunden unverändert steht – die ETS schickt danach keinen Neustart, der
es sonst täte. Die Sperre der ETS-Zugriffe unten gilt für diesen Weg genauso.

### ETS-Zugriff pro Weg sperren

Als Linienkoppler zu einer ungeschützten Linie – Garten, Garage, Carport – ist
das Gerät von dort aus programmierbar. Wer die Adresse kennt, baut eine
Verbindung auf, schreibt Filtertabelle oder `LCCONFIG` um, und die innere
Linie steht offen. Der Programmiertaster hilft nicht: Er ist nur für das
Setzen der physikalischen Adresse nötig, alles danach geht ohne ihn.

Die Karte *ETS-Zugriff* legt deshalb fest, über welchen Weg Management dieses
Gerät überhaupt erreicht:

| Weg | Was darüber kommt |
|---|---|
| TP-Linie | alles von der Linie – der Weg, der draußen liegen kann |
| KNXnet/IP-Tunnel | Tunnel- und Konfigurationsverbindungen aus dem LAN oder WLAN |
| KNXnet/IP-Routing | der Multicast, den jeder andere Router im Netz ebenfalls erreicht |

Vorgabe ist alles offen, wie bisher. Für eine Außenlinie: TP aus, Tunnel an,
Routing je nach Netz. Kommerzielle Geräte kennen dasselbe, etwa den
ETS-Parameter des MDT-IP-Routers, der die Parametrierung über die TP-Linie
sperrt, oder die Telnet-Einstellung `lock` bei Enertex. Die Lösung, die der
Standard vorsieht, ist KNX Data Secure; die kann dieser Stack nicht.

**Was gesperrt wird.** Alles, was an die eigene physikalische Adresse geht,
die lokale Zustellung von Broadcasts – Adresse setzen, Adresse per
Seriennummer setzen, Adresse lesen – und bei Tunnelclients Property-Schreiben
und `M_Reset` per cEMI. Property-*Lesen* per cEMI bleibt offen: Die ETS liest
einige Werte, bevor sie das Gerät als Schnittstelle benutzt, und das soll auch
mit gesperrtem Tunnel gehen. Ein abgewiesenes `T_Connect` bekommt sofort ein
`T_Disconnect` zurück, die ETS meldet das Gerät also gleich als nicht
erreichbar statt erst nach ihrem Timeout.

**Was nicht gesperrt wird.** Die Weiterleitung. Telegramme an andere Geräte,
Gruppentelegramme und Broadcasts gehen weiter wie eingestellt. Gegen
Gruppentelegramme von draußen hilft die Filtertabelle, gegen Zugriffe auf
Geräte der inneren Linie das Sperren physikalisch adressierter Telegramme in
den ETS-Parametern des Kopplers. Die Sperre hier sorgt dafür, dass niemand
diese beiden Einstellungen von draußen zurückdrehen kann. Mitlesen und
Fälschen von Gruppentelegrammen auf der Außenlinie selbst verhindert sie
nicht – das kann nur Secure.

**Wo die Einstellung liegt.** In NVS (`sbip-ets`), geändert nur über das
Dashboard (`POST /api/knx/ets_access`) und über Taster, nie über KNX – eine
Sperre, die sich über den gesperrten Weg aufheben ließe, wäre keine. Ein
KNX-Master-Reset und *ETS-Programmierung löschen* lassen sie stehen,
Werkeinstellungen setzen sie auf offen zurück. Aussperren kann man sich
damit nicht: Das Dashboard bleibt immer erreichbar.

**Freigabe auf Zeit.** Die Schaltfläche in der Karte oder ein Taster mit
Funktion 5 öffnet alle Wege für 15 Minuten. Solange die ETS weiter mit dem
Gerät spricht, verlängert sich das um jeweils eine Minute, damit ein Download
nicht mittendrin abreißt. Ein zweiter Druck beendet die Freigabe, ein
Neustart ebenso. Damit lässt sich alles dauerhaft sperren und nur für den
Moment der Programmierung am Gerät öffnen.

**Wie es gebaut ist.** Patch 17 in [scripts/patch_knx.py](scripts/patch_knx.py)
fragt `sbipManagementHook` aus [src/ets_access.cpp](src/ets_access.cpp) an
den drei Stellen, an denen `NetworkLayerCoupler` an den eigenen Stack
zustellt, und in `CemiServer`. Tunnelrahmen kommen über die TP-Schicht
herein, weil `bau091A` den cEMI-Server dort angehängt hat, und tragen deshalb
den Index der TP-Seite. `dataRequestFromTunnel()` setzt für die Dauer der
Zustellung `sbipFromTunnel`, sodass der Hook sie trotzdem auseinanderhält.

Abgewiesene Zugriffe stehen im Protokoll, höchstens eine Zeile je zehn
Sekunden, und in der Karte mit Weg, Absender und Zeitpunkt. Abgewiesene
Broadcasts zählen nicht mit: Auf eine Adressabfrage antwortet jedes Gerät der
Linie, das ist kein Zugriffsversuch.

### Alle Gruppentelegramme weiterleiten

Ein Koppler ohne Filtertabelle sperrt jedes Gruppentelegramm – laut Norm
richtig, und für jemanden, der schlicht eine IP-Schnittstelle will, unbrauchbar.
Deshalb entscheidet `KnxLink::applyRouting()` das automatisch:

| Zustand | Was gilt |
|---|---|
| noch kein ETS-Download | alles wird weitergeleitet |
| ETS hat programmiert | die geladene Filtertabelle entscheidet |
| Schalter eingeschaltet | alles wird weitergeleitet, auch mit Tabelle |

Der Übergang passiert von selbst: `superviseRouting()` sieht sekundenweise nach,
ob sich `knx.configured()` geändert hat, und zieht nach. Das gilt in beide
Richtungen – wer die ETS-Programmierung löscht, bekommt die Weiterleitung
zurück. Der Schalter auf der Startseite (`POST /api/knx/routing`,
`unfiltered=1`) bleibt als **Übersteuerung** darüber erhalten und wird
gespeichert.

Technisch setzt das `sbipRouteUnfiltered` und lässt
`isGroupAddressInFilterTable()` **vor** der Prüfung des Ladezustands `true`
zurückgeben. Der Patch dazu steht in
[scripts/patch_knx.py](scripts/patch_knx.py).

Das Statusdokument nennt beides: `knx_route_all` ist der Schalter,
`knx_route_all_active` das, was der Stack tatsächlich tut.

Der Schalter ist im Dashboard mit einer Rückfrage versehen: Wer die Filterung
projektiert hat, will sie normalerweise auch. Nur einschalten, wenn dieses Gerät
die einzige Verbindung zwischen Linie und IP ist – zwei Koppler ohne Filter
erzeugen Telegrammschleifen.

### Einzelne Geräte am TP erreichen, solange nichts programmiert ist

Derselbe Schalter gilt für physikalische Adressen, und zwar aus demselben
Grund. Ohne ETS-Download trägt das Gerät seine Werksadresse **15.15.0**. Der
Stack liest daraus die eigene Linie ab und wirft weg, was woanders hingehört:

```cpp
if (_couplerType == LineCoupler && srcIfIndex == kPrimaryIfIndex)
    if (ZS != ownSNA)
        return false;              // IGNORE_TOTALLY
```

Eine Anfrage an `1.1.3` gehört nicht zu `15.15.x` – also weg damit. Für einen
Linienkoppler ist das genau richtig. Für ein Gerät, das noch gar nicht weiß, wo
es steht, ist es fatal: Das Auslesen von Geräteinformationen über TP scheitert,
ohne dass irgendwo ein Fehler auftaucht. Das Telegramm ist einfach nicht da.

Dieselbe Rechnung steht ein zweites Mal im Stack, eine Ebene tiefer, und *die*
war der eigentliche Grund. `DataLinkLayer::dataRequestFromTunnel()` endet in
`sendFrame()`, aber davor liegen drei vorzeitige Rücksprünge:

```cpp
if (isRoutedPA(frame.destinationAddress()))
    return;
```

„Routed" heißt hier: *Eine andere Linie besitzt diese Adresse, der Koppler
trägt sie hin, ich muss sie nicht selbst auf TP legen.* Unprogrammiert sieht
jede echte Adresse fremd aus – und so verließ jede ETS-Anfrage das Gerät über
den Routing-Multicast statt über die Busleitung. Die Aufzeichnung zeigte genau
das: `Tunnel;RX 15.15.1 → 1.1.1`, danach `IP;TX`, und auf TP nichts.

Beide Stellen hängen jetzt am selben Schalter. Die Zustellung an das Gerät
selbst hängt an keiner von beiden – die entscheidet sich in
`routeDataIndividual()` weiter oben am Vergleich mit der eigenen Adresse.

Damit deckt der eine Schalter beide Fälle ab:

| Zustand | Gruppentelegramme | physikalisch adressierte |
|---|---|---|
| noch kein ETS-Download | alles durch | alles durch |
| ETS hat programmiert | Filtertabelle | Linienfilter des Kopplers |
| Schalter eingeschaltet | alles durch | alles durch |

### Wenn die ETS trotzdem nichts sieht

Der Busmonitor zeigt mit `Tunnel;TX`, dass ein Telegramm das Gerät in Richtung
Tunnelverbindung verlassen hat. Das beweist nur den Absendevorgang, nicht die
Ankunft – und genau diese Lücke hat mehrere Testrunden gekostet.

Ein Tunnelrahmen muss vom Client quittiert werden; die Bibliothek nahm die
Quittung entgegen und verwarf sie kommentarlos. Jetzt wird je Tunnel gezählt,
wie viele Rahmen seit der letzten Quittung offen sind. Bleiben zehn Rahmen in
Folge unquittiert, steht einmal pro Verbindung im Protokoll:

```
KNX: the tunnel client on channel 0x3, 1.1.246 is not acknowledging anything
we send. The frames leave this device, so they are lost on the way (firewall,
router between the subnets) or the client rejects them.
```

Quittiert der Client danach doch wieder, folgt
`KNX: the tunnel client on channel 0x3 acknowledges again`. Eine neue
Verbindung beginnt bei null; ein Client, der früher einmal stumm war, belastet
spätere Verbindungen also nicht.

Erscheint die Zeile, liegt der Fehler **hinter** dem Gerät – typischerweise
eine Firewall auf dem ETS-Rechner oder der Router zwischen zwei Subnetzen.
Erscheint sie nicht, quittiert die ETS, und die Telegramme kommen an.

### „Mehr als ein Gerät im Programmiermodus"

Beim Vergeben der physikalischen Adresse meldete die ETS das, obwohl nur
dieses eine Gerät im Programmiermodus war. Es war auch nur eines – die ETS
bekam die Antwort mehrfach.

**Die Messung.** Der Busmonitor zeigt es beim Programmieren:

| ms | Seite | Ri. | Quelle | Dienst | Hop |
| --- | --- | --- | --- | --- | --- |
| 443481 | Tunnel | TX | 1.1.5 | IndividualAddressRead | 6 |
| 443482 | IP | TX | **15.15.0** | IndividualAddressResponse | 6 |
| 443483 | TP | TX | **15.15.0** | IndividualAddressResponse | 6 |
| 443540 | **TP** | **RX** | **1.1.255** | **IndividualAddressResponse** | **4** |
| 443541 | Tunnel | TX | 1.1.255 | IndividualAddressResponse | 4 |

Zeile 2 und 3 sind die eigene Antwort, abgesendet als `15.15.0`. Zeile 4 ist
dieselbe Antwort, 58 ms später **von der Busleitung** zurück – aber unter der
Quelladresse `1.1.255`. Über Zeile 5 geht sie an die ETS.

Die ETS bekommt also zwei `IndividualAddressResponse` von zwei verschiedenen
Absendern und schließt daraus: **mehr als ein Gerät im Programmiermodus.**

**Wer ist `1.1.255`?** Eine ersetzte Quelladresse ist die Signatur eines
KNXnet/IP-Interfaces im Tunnelbetrieb – es trägt seine eigene Tunneladresse
ein. Auf derselben TP-Linie hängt demnach ein **zweites Gerät**, das die Linie
mit demselben IP-Netz verbindet, den Routing-Multicast aufnimmt und auf den
Bus legt. Der Zeitversatz von 30–60 ms ist die Übertragungsdauer auf TP1, die
fehlenden Hop-Zähler stammen von diesem Gerät.

**Das ist kein Fehler dieser Firmware, sondern der Anlage.** Zwei ungefilterte
Koppler zwischen einer Linie und einem IP-Netz erzeugen genau das; der
Hop-Zähler begrenzt die Schleife nur. Abhilfe: das zweite Interface während
der Programmierung vom Netz nehmen, oder so projektieren, dass nur eines von
beiden koppelt.

**Die Firmware sagt es jetzt selbst.** `BusMonitor::watchForLoop()` merkt sich
Ziel und Nutzlast jedes gesendeten Telegramms und vergleicht sie mit dem, was
kurz darauf von der Busleitung hereinkommt. Stimmt alles überein außer der
Quelladresse, steht das im Protokoll:

```
KNX: telegram loop - 7 frame(s) we sent came back from the bus as 1.1.255.
A second device bridges this line to the same IP network; ETS will see every
answer twice.
```

Der Hop-Zähler wird bewusst nicht verglichen – den hat das andere Gerät schon
verändert.

> **Warum kein Filter dagegen hilft.** Die zurückkommende Antwort trägt nicht
> mehr unsere Absenderadresse, sondern die des anderen Geräts. Sie ist von
> einem echten Fremdtelegramm nicht zu unterscheiden – wer sie verwirft,
> verwirft irgendwann berechtigten Busverkehr. Deshalb meldet die Firmware den
> Befund, statt ihn zu verstecken.

**Der Stack merkt es und tut nichts.** In `DataLinkLayer::frameReceived()`:

```cpp
if (source == ownAddr)
    _deviceObject.individualAddressDuplication(true);
```

Danach läuft die Verarbeitung ganz normal weiter, inklusive Weiterleitung.

Der siebte Patch in [scripts/patch_knx.py](scripts/patch_knx.py) verwirft
deshalb im **Multicast-Empfangspfad** alles, was von uns stammt – erkennbar an
zwei unabhängigen Merkmalen:

| Merkmal | Bedeutung |
| --- | --- |
| Absender-IP ist die eigene | echtes Socket-Loopback |
| Quelladresse ist die eigene PA | es war unterwegs und kam zurück |

Auf die Byte-Reihenfolge kommt es an: `readBytesMultiCast()` dreht den
Absender mit `htonl()`, `currentIpAddress()` reicht die Netzwerkreihenfolge
von `IPAddress` durch – ein roher Vergleich träfe nie zu.

**Wer die Schleife schließt, sagt das Protokoll.** Der Patch ruft
`sbipLoopHook` auf, definiert in [src/knx_link.cpp](src/knx_link.cpp), und
dort steht höchstens alle zehn Sekunden eine Zeile:

```
KNX: dropped 14 looped telegram(s), last from 192.168.179.7 source 15.15.0 (our address from elsewhere)
```

Sagt sie *our own IP*, spiegelt der eigene Socket. Nennt sie eine **fremde
IP**, gibt es ein zweites Gerät, das dieselbe TP-Linie mit demselben IP-Netz
verbindet – dann ist die Schleife im Anlagenaufbau begründet und nicht in
dieser Firmware. Zwei ungefilterte Koppler zwischen einer Linie und einem
IP-Netz erzeugen sie prinzipbedingt; der Hop-Count begrenzt sie nur.

> **Drei Sackgassen, nicht wiederholen.**
>
> 1. Die Tunnel-Spiegelung in `DataLinkLayer::sendTelegram()` für selbst
>    erzeugte Telegramme unterdrücken. Für einen Tunnel-Client ist sie der
>    **einzige** Weg, auf dem ihn eine Antwort erreicht – ein Tunnel empfängt
>    keinen Routing-Multicast. Die ETS sah das Gerät danach überhaupt nicht
>    mehr im Programmiermodus.
> 2. Nur auf Socket-Loopback setzen. Die gemessenen Hop-Counts widerlegen das:
>    Loopback dekrementiert nicht.
> 3. Dieselbe Prüfung nach `DataLinkLayer::frameReceived()` legen. Das trifft
>    **jeden** Empfangspfad, auch die Tunnel-Zustellung – und ein getunneltes
>    Telegramm muss lokal zugestellt werden, egal welche Adresse es trägt.
>    Danach war das Gerät in den Adaptereinstellungen der ETS nicht mehr
>    erreichbar. Deshalb sitzt die Prüfung jetzt ausschließlich im
>    Multicast-Empfang.

> Die unfilterte Weiterleitung oben ist **nicht** die Ursache – sie wirkt nur
> auf `isGroupAddressInFilterTable()`, und ein Broadcast mit Zieladresse 0
> durchläuft diese Prüfung ohnehin nicht.

### Die Adresse muss auf `.0` enden

**Das Gerät ist ein Koppler, und die ETS darf ihm keine Teilnehmeradresse
geben.** Wird ihm etwa `1.1.5` statt `1.1.0` zugewiesen, findet die ETS es
zwar noch über Broadcasts – der Programmiermodus wird angezeigt –, aber kein
physikalisch adressiertes Telegramm kommt mehr an oder heraus.

Der Grund steht in `NetworkLayerCoupler::evaluateCouplerType()`:

```cpp
if ((_deviceObj.individualAddress() & 0x00FF) == 0x00)
{
    // Device is a router: x.y.0 -> LineCoupler, x.0.0 -> BackboneCoupler
}
else
{
    // Device is not a router, check if TP1 bridge or TP1 repeater
    /*  ... vollständig auskommentiert ...  */
}
```

Der `else`-Zweig ist oben unfertig. `_couplerType` behält dann, was vorher
darin stand, und `routeDataIndividual()` steigt mit
*„unknown coupler type“* wortlos aus – jedes physikalisch adressierte
Telegramm wird verworfen. Broadcasts laufen weiter, weshalb das Gerät
auffindbar bleibt und der Fehler schwer zu sehen ist.

Die Firmware warnt deshalb im Protokoll, sobald die Adresse nicht auf `.0`
endet:

```
KNX: WARNING - address 1.1.5 does not end in .0, so the stack cannot tell
which coupler this is and drops every physically addressed telegram.
```

> Nicht zu verwechseln mit den **Tunnel-Adressen**: Die dürfen und sollen
> Teilnehmeradressen sein (`1.1.5` und so weiter). Nur die **Geräteadresse**
> des Kopplers selbst muss auf `.0` enden.

### Antworten an einen Tunnel landeten auf der Busleitung

Nachdem die ETS dem Gerät die Adresse `1.1.0` gegeben hatte, scheiterte jeder
weitere Zugriff über den Tunnel. Der Busmonitor zeigt beide Fälle
nebeneinander:

| Weg der ETS | Anfrage | Antwort |
| --- | --- | --- |
| Routing, Quelle `0.0.1` | `IP;RX` | `IP;TX` → kommt an |
| Tunnel, Quelle `1.1.4` | `IP;RX` | **`TP;TX`** → geht auf den Bus |

Die Weiche dafür ist `DataLinkLayer::sendTelegram()`:

```cpp
if (getEntityIndex() == 1 && addrType == IndividualAddress)
    if (isTunnelingPA(destinationAddr))
        sendTheFrame = false;   // nicht auf TP, der Empfänger sitzt im Tunnel
```

`isTunnelingPA()` fragte dazu `DataLinkLayer::_ipParameters` – einen Zeiger,
der auf der TP-Schicht **nie zugewiesen wird**. Der vierte Patch hatte das
seinerzeit mit einem Null-Test entschärft und die Funktion `false` antworten
lassen; der Kommentar dort nannte das *„nur eine Optimierung“*. Das war
falsch. Es ist die Entscheidung, ob eine Antwort den Empfänger überhaupt
erreicht.

Auffällig wird das erst, wenn die **Tunneladresse in derselben Linie liegt
wie das Gerät** – also genau dann, wenn die ETS mit der Projektierung fertig
ist. Vorher (`0.0.1` gegen `1.1.0`) führt derselbe Code die Antwort korrekt
über die IP-Seite.

**Der naheliegende Fix hilft trotzdem nicht.** Lässt man `isTunnelingPA()`
wahrheitsgemäß antworten – die Auskunft dazu liegt in
`IpDataLinkLayer::isTunnelAddress()`, erreichbar über den cEMI-Server –, dann
unterbleibt der Versand auf TP, und die Antwort taucht **nirgends** mehr auf:
weder `TP;TX` noch `Tunnel;TX`. Die Spiegelung in den Tunnel am Ende von
`sendTelegram()` funktioniert also unabhängig davon nicht.

Solange das nicht geklärt ist, bleibt dieser achte Patch **abgeschaltet** –
er steht auskommentiert in [scripts/patch_knx.py](scripts/patch_knx.py). In
dieser Anlage nimmt ein zweites Interface auf der Linie den Rahmen vom Bus
auf und trägt ihn zur ETS; der falsche Weg ist hier besser als gar keiner.

> **Vor dem Wiedereinschalten prüfen:** Erzeugt eine Antwort an einen
> Tunnel-Client eine `Tunnel;TX`-Zeile im Busmonitor? Erst wenn ja, ist der
> Patch ein Fortschritt.

Broadcasts sind nicht betroffen – `IndividualAddressRead` wird zuverlässig
beantwortet. Es trifft nur Punkt-zu-Punkt-Verkehr an die eigene Adresse, also
genau das, was ein Applikationsdownload braucht.

### Ein geänderter Patch greift nicht von selbst

Jeder Patch sucht seinen Anker einmal und ersetzt ihn. Danach ist der Anker
weg – eine **geänderte** Fassung desselben Patches findet also nichts mehr und
tut stillschweigend gar nichts. Die Bibliothek bleibt auf dem Stand, den sie
beim ersten Bauen bekommen hat.

Das hat eine komplette Testrunde gekostet: Geprüft wurde eine Firmware, die
den zu prüfenden Fix gar nicht enthielt – erkennbar nur daran, dass im
Protokoll noch die alten Diagnosemeldungen standen.

Deshalb legt das Skript neben der Bibliothek einen **Stempel** mit seinem
eigenen SHA-256 ab. Weicht er ab, wird die Bibliothek entfernt und der Build
mit einem Hinweis abgebrochen:

```
patch_knx.py: the KNX library was patched by an older version of this script.
It has been removed - run the build again and PlatformIO will fetch and patch
a fresh copy.
```

Der nächste Lauf holt eine unberührte Kopie und patcht sie vollständig. Von
Hand geht dasselbe:

**Windows (PowerShell)**

```powershell
Remove-Item -Recurse -Force .pio\libdeps\esp32s3
```

**Linux**

```bash
rm -rf .pio/libdeps/esp32s3
```

> Wer einen Patch ändert, muss also nichts weiter tun als zweimal bauen. Wer
> einen Fehler sucht, sollte umgekehrt misstrauisch werden, wenn das Protokoll
> Meldungen zeigt, die es im aktuellen Quelltext nicht mehr gibt.

### Wenn ein Endpunkt den anderen verschluckt

*Partition wechseln* meldete im Protokoll `OTA: upload accepted, rebooting
shortly` – die Antwort des **Datei-Uploads**. Ein Klick, der die Startpartition
setzen sollte, landete also im Upload-Handler, der brav neu startete, ohne
etwas umzuschalten.

Der Grund ist die Vorgabe von `AsyncURIMatcher`:

```cpp
(_value == path) || path.startsWith(_value + "/")
```

`/api/ota` beantwortet damit auch `/api/ota/switch`, und der **zuerst
registrierte** Handler gewinnt. Dieselbe Falle traf `/api/hwconfig`, das
`/api/hwconfig/reset` abfing – deshalb blieb *Profil im Gerät löschen* ohne
Wirkung.

Betroffen sind nur Paare mit **derselben HTTP-Methode**; bei GET gegen POST
greift die Zuordnung nicht. Beide sind jetzt exakt gebunden:

```cpp
server.on(AsyncURIMatcher::exact("/api/ota"), HTTP_POST, ...);
server.on(AsyncURIMatcher::exact("/api/hwconfig"), HTTP_POST, ...);
```

> **Regel für neue Routen:** Wer einen Endpunkt anlegt, der Präfix eines
> anderen mit gleicher Methode ist, braucht `exact()`. Das Symptom ist tückisch,
> weil der falsche Handler mit *Erfolg* antwortet.

### Verworfene UDP-Pakete: der Fehler, der sich beim Messen versteckte

Ein Befund, der für einen Logikfehler keinen Sinn ergibt: Mit dem
`*_trace`-Build gelangen Adressvergabe und Applikationsdownload, mit dem
normalen Build scheiterten dieselben Vorgänge. Der Unterschied zwischen
beiden ist nur Zeit – der Trace bremst den Sendeweg.

Die Ursache stand die ganze Zeit im Protokoll:

```
sendBytesUniCast endPacket fail
```

`Esp32Platform::sendBytesUniCast()` meldete den Fehlschlag und gab trotzdem
Erfolg zurück:

```cpp
if (_udp.endPacket() == 0)
    println("sendBytesUniCast endPacket fail");
...
return true;                 // auch nach dem Fehlschlag
```

Wenn die Sendepuffer des WLAN-Treibers bei dicht aufeinanderfolgenden
Telegrammen volllaufen, weist er das Paket ab. Es war damit verloren, ohne
dass ein Aufrufer reagieren konnte – ein Tunnel-Client bekam seine Antwort
einfach nie. Beim Herunterladen einer Applikation folgen Telegramme dicht
aufeinander, deshalb traf es genau diesen Fall.

Der neunte Patch wiederholt den Versuch:

```cpp
for (uint8_t sbipTry = 0; sbipTry < 3; sbipTry++)
{
    if (sbipTry > 0) delayMicroseconds(400);
    if (_udp.beginPacket(ucastaddr, port) != 1) continue;
    _udp.write(buffer, len);
    if (_udp.endPacket() != 0) return true;
}
println("sbip: a unicast frame was refused three times and is lost");
return false;
```

Die Pause bleibt unter dem Quittungsfenster des TP-UART (1,4 ms), weil das
auf dem Haupttask neben `knx.loop()` läuft – und sie fällt nur auf dem
Fehlerpfad an. Der Rückgabewert ist jetzt ehrlich, wodurch auch die Prüfung
in `sendFrameToTunnel()` erstmals etwas bewirkt.

> **Lehre:** Ein Fehler, der mit eingeschalteter Diagnose verschwindet, ist
> ein Zeitproblem. Und eine Funktion, die einen Fehler meldet und danach
> Erfolg zurückgibt, verhindert jede Reaktion darauf.

#### Die andere Hälfte: Multicast

Derselbe Fehler, umgekehrt ausgelöst. Die ETS programmierte über
KNXnet/IP-Routing, und der Download scheiterte genau dann, wenn im Dashboard
der Busmonitor mitlief. Ohne ihn kam sie weiter.

`sendBytesMultiCast()` sah sich das Ergebnis gar nicht erst an:

```cpp
_udp.beginMulticastPacket();
_udp.write(buffer, len);
_udp.endPacket();
return true;
```

Der Monitor lud beim Mitverfolgen alle anderthalb Sekunden seine neuesten
400 Telegramme komplett neu, rund 100 KB, so schnell der ESP32 senden konnte.
Das füllte die Sendepuffer, `sendto()` wies die Antworten an die ETS ab, und
die ETS wartete, bis sie aufgab. Sichtbar war davon nichts: Der Busmonitor
trägt einen Rahmen **vor** dem Senden ein, er stand also als „TX“ da, und die
Ablehnung meldete das Framework über `log_e()` nur auf der seriellen
Schnittstelle.

Behoben ist es an beiden Enden. Patch 9b wiederholt einen abgelehnten
Multicast-Rahmen wie Patch 9 einen Unicast und schreibt ins Protokoll, wenn
auch das scheitert. Und Busmonitor wie Protokollfenster holen beim
Mitverfolgen nur noch, was seit dem letzten Abruf dazugekommen ist.

> Ein „TX“ im Busmonitor heißt: Die Firmware hat den Rahmen abgeschickt, nicht
> dass er das Gerät verlassen hat. Steht im Protokoll `sbip: a multicast frame
> was refused three times and is lost`, ist genau das passiert.

### Den KNX-Stack mitlesen: `*_trace`

Der Stack entscheidet vieles im Stillen – an welchen Tunnel ein Rahmen geht,
warum einer verworfen wird, auf welche Seite ein Koppler leitet. Das mit
Wegwerf-Patches zu verfolgen hieß, die Bibliothek jedes Mal neu zu patchen und
die Instrumentierung danach wieder zu verlieren.

Deshalb stehen die Messpunkte fest in
[scripts/patch_knx.py](scripts/patch_knx.py), umschlossen von
`#ifdef SBIP_KNX_TRACE`. Im normalen Build kosten sie nichts – nachgemessen
928 Byte Unterschied, alles davon Zeichenketten im Trace-Build.

**Windows (PowerShell)**

```powershell
& "$env:USERPROFILE\.platformio\penv\Scripts\platformio.exe" run -e esp32s3_trace
```

**Linux**

```bash
pio run -e esp32s3_trace
```

Das Ergebnis liegt in `.pio/build/esp32s3_trace/firmware.bin` und lässt sich
wie jede andere Firmware über das Dashboard einspielen. Die Ausgaben laufen
durch das normale Protokoll, sind also dort lesbar.

> Der erste Build einer `*_trace`-Umgebung dauert einige Minuten: PlatformIO
> legt einen eigenen Bibliotheksbaum an und patcht ihn neu.

Was dabei sichtbar wird:

```
sbip: mirror 1.1.0 -> 1.1.4 (individual)
  slot 0 channel 0x1 address 1.1.4 data
  slot 1 channel 0x0 address 1.1.5 config
sbip: no tunnel to take the indication for 1.1.4 -> 1.1.0 - dropped
```

Der erste Block nennt die Entscheidungsgrundlage beim Weiterreichen an einen
Tunnel: Absender, Empfänger, Adressart und den Zustand jedes Kanals. Die
zweite Zeile sagt, welche der drei Zustellwege aufgegeben hat – *request*,
*confirmation* oder *indication*. Die drei auseinanderzuhalten ist wesentlich:
Eine fehlende Bestätigung bremst die ETS schon vor dem Verbindungsaufbau, eine
fehlende Antwort erst danach.

> `no tunnel ... indication ...` allein ist **harmlos**. Diese Meldung
> entsteht beim Weiterreichen eines *eingehenden* Telegramms an die übrigen
> Tunnel; den Absender selbst überspringt der Stack absichtlich, und bei nur
> einer offenen Verbindung bleibt dann niemand übrig.

### Die Geräteidentität

Die ETS sucht zu jedem Gerät die passende Produktdatenbank über eine Handvoll
Werte, die das Gerät über sich meldet. Stimmen sie nicht mit der knxprod
überein, lässt sie keinen Download zu.

| Wert | Property | Woher er in der knxprod stammt |
| --- | --- | --- |
| Herstellerkennung | `PID_SERIAL_NUMBER`, `PID_PROG_VERSION` | Ordner- und Dateiname `M-00FA` |
| Applikationsnummer und -version | `PID_PROG_VERSION` | `ApplicationNumber`, `ApplicationVersion` |
| Geräteversion | `PID_VERSION` | `Hardware.xml`, `VersionNumber` |
| Hardwaretyp, sechs Oktette | `PID_HARDWARE_TYPE` | steht in keiner knxprod |
| Bestellnummer, zehn Zeichen | `PID_ORDER_INFO` | `Product`, `OrderNumber` |
| Maskenversion | `PID_DEVICE_DESCRIPTOR` | `MaskVersion` |
| verwaltete Tunneladressen | `PID_ADDITIONAL_INDIVIDUAL_ADDRESSES` | `AdditionalAddressesCount` |

**Diese Werte stehen im Gerät und lassen sich im Dashboard ändern**, Karte
*Geräteidentität*. Gespeichert werden sie in NVS; die Defines in
`include/interface_config.h` sind nur die Vorgabe für ein Gerät, das noch
nichts Eigenes gespeichert hat, und der Rückfall, wenn das Gespeicherte
abgelehnt wird. Gelesen wird die Kennung genau einmal, vor `knx.start()` –
jede Änderung wirkt deshalb erst nach einem Neustart.

Drei Dinge lassen sich **nicht** zur Laufzeit ändern:

1. **Die Maskenversion.** Sie ist hier keine Zahl, sondern eine Klasse:
   `Bau091A`. Aus der Maske leitet die ETS ab, wie sie das Gerät programmiert.
   Eine andere Maske in `PID_DEVICE_DESCRIPTOR` zu schreiben wäre eine Lüge,
   nach der die ETS dann handelt – eine knxprod für eine andere Maske wird
   deshalb abgelehnt statt angepasst.
2. **Die Tunnelanzahl.** `KNX_TUNNELING` bestimmt Feldgrößen im Stack. Ein
   Produkt, das *weniger* Adressen verwaltet als das Image bietet, wird
   angenommen – die übrigen bleiben dann aber so, wie der Stack sie aus der
   Gerätadresse abgeleitet hat, und die ETS weiß nichts von ihnen. Mehr wird
   abgewiesen; dafür ist `KNX_TUNNELING` in `platformio.ini` anzuheben.
3. **Die Ladeprozedur.** Jede knxprod bringt eine Liste von Schritten mit, die
   die ETS beim Download am Gerät ausführt. Schreibt einer davon eine
   Property, die dieser Stack nicht hat, bricht der Download genau dort ab.
   Deshalb prüft das Dashboard die Prozedur, bevor die Datei übernommen wird.

> Ändern sich **Herstellerkennung, Hardwaretyp oder Geräteversion**, verwirft
> `Memory::readMemory()` beim nächsten Start das gesamte Flash-Abbild:
> Filtertabelle und Gruppenadressen sind weg, das Gerät gilt als nie
> programmiert. Das ist beabsichtigt – ein Gerät, das sich als etwas anderes
> ausgibt, darf die Tabellen des Vorgängers nicht weiterbenutzen. Die
> physikalische Adresse wird vorher beiseitegelegt und nach dem Neustart
> zurückgeschrieben, sodass die ETS das Gerät an seiner alten Adresse wieder
> findet und nur neu laden muss.

**Beim Update von einer Firmware mit anderer Vorgabekennung** gilt dasselbe,
nur ungefragt: Das Gerät startet mit der Selfbus-Kennung, der Stack verwirft
das Abbild, und die ETS muss neu laden – auch die physikalische Adresse ist
dann weg, denn die rettet nur eine Änderung über das Dashboard, nicht ein
Firmwarewechsel. Wer die alte Kennung behalten will, stellt sie nach dem
Update im Dashboard wieder her (von Hand oder über die knxprod); der Download
aus der ETS ist trotzdem einmal fällig. Es lohnt sich deshalb, die Kennung
**vor** dem Update über *JSON speichern* zu sichern.

### Eine knxprod einlesen

Im Bearbeiten-Dialog der Karte *Geräteidentität* lässt sich eine knxprod
auswählen. **Ausgewertet wird sie im Browser**, nicht im Gerät: Eine knxprod
ist ein ZIP-Archiv mit XML darin, und beides auf dem ESP32 auszupacken wäre
ein Entpacker und ein XML-Parser für sieben Zahlen. Der Browser hat beides
eingebaut – ZIP über das Central Directory, `deflate` über
`DecompressionStream`, XML über den `DOMParser`. Zum Gerät gehen nur die
Zahlen, rund fünfzig Byte; die Datei verlässt den Rechner nicht.

Drei Werte stehen schon im **Namen** des Eintrags und brauchen gar kein
Auspacken: `M-00FA/M-00FA_A-0001-01-0000.xml` ist Hersteller `0x00FA`,
Applikation `0x0001`, Version `0x01`. Alles weitere kommt aus dem XML –
`MaskVersion`, `AdditionalAddressesCount`, `VersionNumber`, `OrderNumber` und
die Ladeprozedur.

> Die Zahlen stehen in den XML-Attributen **dezimal**, in den Dateinamen
> **hexadezimal**. `ApplicationNumber="4660"` und `A-1234` wären dasselbe.

Danach zeigt der Dialog, was beim Download aus dieser Datei passieren würde:

* Maske und Tunnelanzahl gegen das, was dieses Image kann.
* Jeder `LdCtrlWriteProp` der Ladeprozedur gegen die Objekte und Properties
  des laufenden Stacks. Die Liste dafür kommt vom Gerät selbst
  (`/api/knx/objects`); aufgezählt wird sie über
  `InterfaceObject::readPropertyDescription()`, also über denselben Weg, den
  auch die ETS ginge. `ObjType` nennt den Objekttyp direkt, `ObjIdx` die
  Position in der Objektliste des Geräts – beide Schreibweisen kommen vor.
* Die Speicherschritte gegen die Größe des KNX-Speichers.

Fehlt eine Property, sagt der Dialog welche und in welchem Objekt. Genau das
war der Grund für die einzige produktspezifische Anpassung am Stack, siehe
unten.

**Ob die Datei signiert ist, spielt für das Gerät keine Rolle.** Es liest
sieben Zahlen, keine Prüfsumme. Die Signatur betrifft allein den Import in die
ETS; Werkzeuge wie SB-Project prüfen sie nicht.

### Eine fremde Produktdatenbank verwenden

Weil die Kennung im Gerät liegt und aus einer knxprod gelesen werden kann,
**kann sich dieses Gerät auch als ein anderes ausgeben** – als ein
vorhandenes Produkt, dessen Verhalten es ohnehin nachbildet. Dafür genügt es,
dessen knxprod im Bearbeiten-Dialog einzulesen; nach dem Neustart meldet sich
das Gerät mit dieser Kennung, und die ETS lässt den Download zu.

**Die Firmware bringt dafür nichts mit.** Sie enthält keine fremde Kennung,
keine fremde Produktdatenbank und keinen Verweis auf ein fremdes Produkt. Wer
diesen Weg geht, tut es mit seiner eigenen Kopie der Datei und auf eigene
Entscheidung; ob die Lizenz des Herstellers das deckt, ist zwischen ihm und
dem Hersteller zu klären. Ohne ein eingelesenes knxprod bleibt es bei der
Selfbus-Kennung.

Damit das überhaupt aussichtsreich ist, muss das fremde Produkt **dieselbe
Maskenversion 091A** verwenden – sonst lehnt der Dialog die Datei ab, denn
aus der Maske leitet die ETS ab, wie sie das Gerät programmiert. Passt die
Maske, bleibt die Kopplerlogik unberührt und nur die Identität wechselt.

Zwei Dinge entscheiden dann noch, ob der Download durchläuft, und beide
benennt die Prüfung im Dialog:

* **`AdditionalAddressesCount`** muss zu `KNX_TUNNELING` passen, siehe oben.
* **Die Ladeprozedur** darf nur Properties schreiben, die dieser Stack hat.
  Herstellereigene Properties (ab 200) sind der typische Stolperstein; zwei
  davon, 204 und 209 im KNXnet/IP-Parameterobjekt, legt
  `scripts/patch_knx.py` an, weil sie auf Kopplern dieser Maske vorkommen.
  Fehlt eine andere, sagt der Dialog welche – und der Download ist an genau
  dieser Stelle zu Ende.

Was keine knxprod hergibt, ist die Hardwarekennung `PID_HARDWARE_TYPE`: sechs
Oktette, die in den Produktdaten schlicht nicht stehen. Sie bleibt null. Wenn
alles andere zusammenpasst und die ETS die Applikation trotzdem ablehnt, ist
das der erste Wert, an dem zu drehen ist.

### Eine eigene Produktdatenbank

In `knxprod/` liegt eine Produktdatenbank auf Selfbus-Basis, ohne Bezug auf
einen fremden Hersteller. Sie besteht aus den drei XML-Dateien, aus denen eine
knxprod besteht, einem Auszug aus den KNX-Stammdaten und einem Skript, das sie
zusammenpackt:

```
python3 scripts/make_knxprod.py --identity sbip-identity.json
```

Das erzeugt `knxprod/M-00FA_A-0001-02.knxprod` und daneben die JSON-Datei mit
genau denselben Werten, die sich im Dashboard über *JSON laden* einspielen
lässt. Beide Wege führen zum selben Ergebnis – die knxprod lässt sich ebenso
im Bearbeiten-Dialog einlesen.

`--tunnels`, `--app`, `--app-version`, `--manufacturer` und `--order` erzeugen
Varianten; die Ids in den drei Dateien verweisen aufeinander und werden
gemeinsam umgeschrieben. Wichtig ist allein, dass `--tunnels` zu
`KNX_TUNNELING` der Firmware passt.

**Bewusst ohne Parameter und ohne Kommunikationsobjekte.** Dieses Gerät wird
über sein Dashboard eingestellt, nicht über die ETS; Zeitserver-Parameter
gleichzeitig über beide Wege pflegbar zu machen, erzeugte nur
Zustandskonflikte. Und was die ETS an einem Koppler der Maske 091A tatsächlich
einstellt – Filtertabelle und Weiterleitung – schreibt sie über das
Kopplerobjekt, nicht über Applikationsparameter.

**Die Ladeprozedur kommt aus der Maske.** Das Applikationsprogramm ist eine
`MergedProcedure`: Den Ablauf gibt die Definition von MV-091A in den
Stammdaten vor, die Applikation füllt nur deren `LdCtrlMerge`-Stellen. Für
den Download heißt das: Router-Objekt entladen, `LCCONFIG` setzen,
Filtertabelle löschen und an 200h schreiben, Laden abschließen, Neustart.
Die Firmware legt die Tabelle genau dort an (`bau091A.cpp`, 200h, 2000h Byte).

Zwei Dinge sind dafür nötig, und beide fehlten anfangs:

* **`knx_master.xml` im Archiv.** Die ETS hat die Stammdaten eingebaut, andere
  Werkzeuge lesen sie aus der knxprod – jede Herstellerdatei bringt sie mit.
  Ohne sie meldet SB-Project *„Die Produktdatei enthält keine Ladeprozedur für
  diese Maske."* Beigelegt ist nur die Maske MV-091A (Stammdaten Version 1225,
  unverändert), rund 14 KB statt eines halben Megabytes.
* **`LineCoupler0912NewProgrammingStyle="true"`.** MV-091A hat zwei Fassungen.
  Ohne die Option gilt die alte, die BCU1-Speicher an 270h und 282h beschreibt
  – den gibt es in diesem Stack nicht. Die neue lädt alles über das
  Router-Objekt (Objekttyp 6).

Das Programm selbst steuert ein einziges Fragment bei, an MergeId 1 vor dem
ersten Schreibzugriff: die Prüfung, dass `PID_MANUFACTURER_ID` des Geräts zum
Hersteller der Datei passt. `make_knxprod.py` setzt den Wert passend zu
`--manufacturer`. Die Prüfung im Dashboard sieht nur diesen Schritt – die
Schritte aus der Maske stehen nicht in der Applikation.

Zwei Einschränkungen, offen benannt:

1. **Die Herstellerkennung `0x00FA`** ist die Kennung der KNX Association
   selbst – deshalb zeigt die ETS als Hersteller „KNX Association“. Den Namen
   liest sie aus ihren eigenen Stammdaten, nicht aus der knxprod; ändern
   ließe er sich nur über eine andere Kennung. Eine neutrale Kennung für
   „unbekannter Hersteller“ gibt es nicht. `0x00FA` ist die Vorgabe des
   thelsing-Stacks und das, worauf offene Projekte wie OpenKNX aufbauen; für
   den Eigengebrauch ist das gängig. Ein eigenes, registriertes Produkt wird
   daraus nicht – dafür bräuchte es eine eigene Kennung, und die vergibt die
   KNX Association an ihre Mitglieder.
2. **Unsigniert nimmt die ETS die Datei nicht an.** Das Signieren verlangt die
   ETS-Bibliotheken; `make_knxprod.py` kann es nicht. Es schreibt aber neben
   die knxprod dieselbe Datenbank als **eine** XML-Datei, und die signiert
   [OpenKNXproducer](https://github.com/OpenKNX/OpenKNXproducer) mit einer
   installierten ETS:

   ```
   cd knxprod
   OpenKNXproducer knxprod M-00FA_A-0001-02.xml
   ```

   [Kaenx-Creator](https://github.com/OpenKNX/Kaenx-Creator) eignet sich dafür
   **nicht**: Es verwirft beim Import `Options/LineCoupler0912NewProgrammingStyle`.
   Ohne diesen Schalter wählt die ETS für Maske 091A die alte Fassung, die den
   Koppler über BCU1-Speicher programmiert, und bricht mit „unterstützt die
   Managementprozedur 'LoadLCConfigApp' nicht“ ab. Ohne ETS bleibt der
   unsignierte Weg: SB-Project prüft die Signatur nicht.

> **Stand:** Mit OpenKNXproducer signiert, lässt sich die Datei in die ETS 6
> importieren, und die ETS vergibt die physikalische Adresse und lädt die
> Applikation. Die Tunnel erscheinen als zusätzliche physikalische Adressen,
> seit die Liste `BusInterfaces` fehlt – mit ihr führte die ETS sie als
> Secure-Tunnel. Deshalb Applikationsversion 2: Version 1 trug die Liste, und
> ein anderer Inhalt unter gleicher Version steht in der ETS als zweite
> gleichnamige Applikation da. Geprüft ist außerdem, dass die Dateien wohlgeformt sind, dass das Dashboard sie liest,
> dass die Werte darin zur Vorgabekennung der Firmware passen und dass die
> Ladeprozedur der Maske nur Schritte enthält, die SB-Project übersetzen kann.
> Wenn die ETS meckert, ist das XML der Ort, an dem nachzubessern ist – eine
> Datei, kein Firmwarebau.

## KNX Secure

Das Gerät kann **KNXnet/IP Secure** – gesicherte Tunnel, gesichertes Device
Management und gesichertes Routing – und **KNX Data Secure** für sein eigenes
Management. Umsetzung, Belege und offene Punkte stehen in
[SECURE.md](SECURE.md); hier geht es um die Bedienung.

> **Stand:** Umgesetzt nach dem KNX Standard v3.0.0 (03_08_09 KNX IP Secure,
> 03_08_02 Core für TCP, AN193 Access Policies). Die Kryptografie ist Byte für
> Byte gegen die Beispiele in Annex A von 03_08_09 geprüft, und das Gerät
> prüft sie bei jedem Start erneut. Eine Inbetriebnahme mit der ETS 6 und
> Secure Routing gegen einen zweiten Secure-Router sind noch nicht getestet.
> Tunnelling v2, Device Management v2 (cEMI-Transportschicht) und der KNX IP
> System Broadcast, die das Profil „KNXnet/IP Router“ außerdem verlangt, sind
> umgesetzt, aber ebenfalls noch nicht mit der ETS erprobt; was fehlt, steht
> in [SECURE.md](SECURE.md).

### Was sich ohne Secure ändert – fast nichts

Solange die ETS das Gerät nicht sicher in Betrieb nimmt, verhält es sich wie
bisher. Zwei Dinge sind neu und auch dann wirksam:

* **KNXnet/IP über TCP.** Das Gerät kündigt Core-Version 2 an, und die ETS 6
  baut ihre Tunnel dann über TCP auf statt über UDP. Das war vorher
  abgeschaltet, weil der Stack kein TCP kann; jetzt übernimmt es eine Schicht
  zwischen Stack und Netz. Wer damit Probleme hat, schaltet es auf der Karte
  *KNX Secure* ab – nach einem Neustart spricht das Gerät wieder nur UDP.
  Dann gibt es allerdings auch **keine gesicherten Tunnel**: Secure Sessions
  laufen laut Spezifikation ausschließlich über TCP.
* **Die Schlüssel-Properties sind geschützt.** Tool-Key, Backbone-Key,
  Passwort-Hashes und das Sicherheitsobjekt lassen sich nur mit dem Tool-Key
  schreiben und gar nicht lesen – auch ohne Secure-Modus, so will es die
  Spezifikation. Alles andere bleibt offen wie zuvor.

### Der FDSK

Jedes Secure-Gerät hat einen *Factory Default Setup Key*, der bis zur
Inbetriebnahme sein Tool-Key ist. Die ETS erfährt ihn aus dem
**Gerätezertifikat** auf dem Aufkleber. Dieses Gerät erzeugt ihn beim ersten
Start aus dem Hardware-Zufallsgenerator und legt ihn im NVS ab; er übersteht
Firmware-Updates, das Löschen der ETS-Programmierung und den Master-Reset,
nicht aber *Werkseinstellungen* (die löschen das ganze NVS).

Das Dashboard zeigt ihn auf der Karte *KNX Secure* unter
**Gerätezertifikat**: Seriennummer, FDSK und die 36-stellige Form für die
ETS – aber nur, solange er noch der Tool-Key ist. Die Spezifikation verbietet,
den FDSK über irgendeine Schnittstelle auslesbar zu machen (03_05_01 6.1);
das Dashboard ersetzt hier nur den Aufkleber, den dieses Gerät nicht hat, und
schweigt, sobald die ETS einen eigenen Tool-Key gesetzt hat. Die 36 Zeichen
sind Base32 aus Seriennummer, FDSK und einer 4-Bit-Prüfsumme (CRC-4), ohne
die die ETS das Zertifikat ablehnt.

Im Auslieferungszustand ist der FDSK auch der Geräte-Authentifizierungscode
für KNXnet/IP Secure, und Benutzer 1 hat das leere Passwort (03_08_09
2.3.1.3). Wer den FDSK kennt, kann ein Gerät im Auslieferungszustand in Betrieb
nehmen. Deshalb steht er nicht im Statusdokument, sondern nur hinter der
eigenen Anfrage – und der Zugangsschutz des Dashboards gilt auch hier.

### KNX Secure in Betrieb nehmen

1. Produktdatenbank in der Secure-Fassung bauen und signieren:

   ```
   python3 scripts/make_knxprod.py --secure --app-version 3 --identity sbip-identity.json
   ```

   und die Identitätsdatei im Dashboard einspielen (*Geräteidentität →
   JSON laden*, Neustart). Die Fassung trägt `IsSecureEnabled`, die Zahl der
   Benutzer (einer je Tunnel plus der Management-Benutzer) und die
   BusInterfaces, über die die ETS jedem Tunnel ein Passwort gibt.
2. In der ETS das Gerät einfügen, *Secure-Inbetriebnahme* aktivieren und
   das Gerätezertifikat eingeben.
3. Physikalische Adresse vergeben und herunterladen. Die ETS ersetzt dabei
   den FDSK durch einen eigenen Tool-Key, schaltet den Secure-Modus ein und
   lädt Backbone-Key, Geräte-Authentifizierungscode, Passwörter und die
   Zuordnung von Benutzern zu Tunneln.
4. Das Dashboard zeigt danach *Data Secure: aktiv*, *Tool-Key: von der ETS
   gesetzt* und unter *KNXnet/IP Secure* die gesicherten Dienstfamilien.

Ab dann gilt:

| | ungesichert | gesichert |
| --- | --- | --- |
| Tunnel aufbauen | abgewiesen (`E_CONNECTION_TYPE`) | über eine Secure Session (TCP) mit Benutzer und Passwort |
| Device Management (cEMI) | abgewiesen | nur Benutzer 1 (Management); `M_Prop`-Zugriffe gelten trotzdem als anonym und sehen nur die offenen Properties (03_08_09 2.2.1.4.3) |
| Routing-Telegramme | verworfen | mit dem Backbone-Key, Zeitstempel synchronisiert |
| Programmieren des Geräts | abgewiesen | nur mit dem Tool-Key der ETS |
| Suche und Beschreibung | beantwortet | – |

Jeder Benutzer über 1 bekommt nur die Tunnel, die die ETS ihm zuordnet;
ist keiner davon frei, lehnt das Gerät mit `E_NO_MORE_CONNECTIONS` ab; fragt
ein erweitertes CRI nach einer bestimmten Adresse, antwortet es mit
`E_NO_TUNNELLING_ADDRESS`, `E_AUTHORISATION_ERROR` oder
`E_CONNECTION_IN_USE`. Eine Session ohne gültigen Rahmen endet nach 60 s, eine
unangemeldete nach 10 s. Eine TCP-Verbindung darf mehrere Sessions und
Verbindungen tragen; ohne eine davon schließt das Gerät sie nach 10 s Stille.

### Secure Routing

Alle Router eines gesicherten Backbones führen einen gemeinsamen Zeitgeber
in Millisekunden; er ist die Folgenummer jedes Routing-Telegramms und der
Schutz gegen Wiederholungen. Er darf nie zurücklaufen, auch nicht über einen
Stromausfall: das Gerät legt ihn stündlich im NVS ab und setzt ihn beim Start
eine Stunde weiter. Nach dem Start sendet es nach einer zufälligen Pause von
bis zu 10 s ein `TIMER_NOTIFY` und nimmt, bis ein anderer Router die Zeit
bestätigt oder die Frist aus der Latenztoleranz abgelaufen ist, **keine**
gesicherten Routing-Telegramme an – es übernimmt nur deren Zeitstempel. Was es
in dieser Zeit selbst senden will, hält es zurück. Antwortet niemand, führt es
die Zeit fortan selbst. Ein neuer Backbone-Key setzt den Zeitgeber auf 0. Die Karte zeigt, ob das Gerät *Zeitgeber* ist oder
*synchron* einem anderen folgt, und wie viele Telegramme als veraltet
verworfen wurden – eine wachsende Zahl dort heißt, dass die Latenztoleranz in
der ETS zu knapp ist oder zwei Router sich nicht einig werden.

### Zurücksetzen

**Secure-Konfiguration löschen** auf der Karte setzt nur KNX Secure in den
Auslieferungszustand: Tool-Key wieder der FDSK, Sicherheitsobjekt leer,
keine KNXnet/IP-Secure-Schlüssel, keine gesicherten Dienste. Adresse und
Filtertabelle bleiben. Das ist der Weg zurück, wenn das ETS-Projekt mit den
Schlüsseln verloren ist – über KNX gibt es ihn absichtlich nicht, nur hier
und per Master-Reset (der alles löscht).

### IP System Broadcast

Geräte im Auslieferungszustand haben keine passende Adresse; die ETS erreicht
sie per System Broadcast – etwa um die Seriennummern der Geräte im
Programmiermodus zu lesen oder einem KNX-IP-Gerät seine Multicast-Adresse
(und den Backbone-Key) zu geben. Auf IP reist das als eigener Dienst an
224.0.23.12, ungesichert, auch wenn das Routing gesichert ist. Über den Router
hinweg geht es nur, solange die ETS es für jeweils 20 s freischaltet
(`PID_IP_SBC_CONTROL`); die Protokollzeile „IP system broadcast routing on“
zeigt das an. Das Gerät nimmt System Broadcasts nur an, solange seine
Routing-Multicast-Adresse 224.0.23.12 ist.

### Als Koppler

Gesicherte Telegramme anderer Geräte leitet der Koppler unverändert weiter;
Schlüssel braucht er dafür keine, und die Filtertabelle gilt wie für jedes
andere Gruppentelegramm. Ein gesichertes Telegramm ist allerdings um
13 Oktette länger als das ungesicherte; schon Gruppentelegramme mit wenigen
Byte Nutzdaten und praktisch das ganze gesicherte Management brauchen einen
*Extended Frame*.

> **Rahmenlänge auf TP:** Der TP-UART-Emulator auf dem SB-Interface sendet ab
> Version 0.10 Extended Frames bis 64 Oktette, ab 0.14 bis 263 Oktette, und
> meldet das in seiner Antwort auf `U_EmuIdentify` (263 passt erst in die
> 16-Bit-Angabe von Format 4). Der Router übernimmt den Wert nach jeder
> Erkennung des SB-Interfaces und meldet daraus `PID_MAX_APDULENGTH_ROUTING`
> und `PID_MAX_INTERFACE_APDU_LENGTH`: **55** mit 0.10 bis 0.13, **253** ab
> 0.14. TP trüge 254, der Stack verarbeitet eine APDU bis 253 (`NPDU::length()`
> ist `uint8_t`); einen 263-Oktett-Rahmen vom Bus verwirft er (Patch 40).
> Schon 55 reicht für gesichertes Management der Geräte hinter dem Router.
>
> Ein älterer Emulator oder ein echter TP-UART meldet keine Rahmenlänge. Dann
> bleibt es bei Standardrahmen (APDU 15): Gesicherte Telegramme, die in einen
> Standardrahmen passen, gehen durch, **Geräte hinter dem Router lassen sich
> aber nicht sicher programmieren**. Für einen echten TP-UART gibt
> `-DSBIP_TP_MAX_FRAME=<Oktette>` die Rahmenlänge vor: `64` für einen Siemens
> TP-UART 2 (APDU 55), `263` für einen NCN5120/5130 (der Router nutzt davon
> 262, APDU 253). Längere Rahmen gibt der
> Router nicht an den TP-UART weiter, sondern bestätigt sie negativ. Der Router
> selbst ist nicht betroffen – er wird über IP programmiert.

Der Router ist ein *Security Proxy* nach AN192: Ist eine Gruppenadresse auf
einer Seite gesichert und auf der anderen nicht, übersetzt er zwischen beiden,
und Punkt-zu-Punkt- sowie Broadcast-Telegramme lassen sich auf eine Seite
sperren. Die Karte *KNX Secure* zeigt Schlüssel, Übersetzungen und Sperren.
Die ETS bietet ihn nur mit einer Produktdatenbank an, die das ansagt:
`python3 scripts/make_knxprod.py --proxy --app-version 4` (ab ETS 6, noch
ungeprüft) – Einzelheiten in [SECURE.md](SECURE.md), Abschnitt 2.8.

---

## Ethernet (W5500, optional)

Ein W5500-Modul lässt sich per SPI anschließen und wird beim Start
**automatisch erkannt**. Dasselbe Firmware-Image läuft auf Geräten mit und
ohne Ethernet.

### PHY-Betrieb ohne Hardware-IP-Stack

Genau so wird der W5500 hier verwendet. Der ESP-IDF-Treiber schaltet ihn in
den **MACRAW-Modus**: die hartverdrahtete TCP/IP-Engine des Chips bleibt
ungenutzt, er arbeitet nur als MAC/PHY, und lwIP macht den kompletten
IP-Stack.

Das ist keine Geschmacksfrage, sondern Voraussetzung:

* Die vier Hardware-Sockets des W5500 reichen für 10 Tunnel plus Routing nicht.
* KNXnet/IP-Routing braucht **IGMP-Multicast** – der Hardware-Stack kann das
  nur eingeschränkt.
* Der KNX-Stack spricht BSD-Sockets. Er merkt vom Interfacewechsel nichts.

Angenehmer Nebeneffekt: `WiFiUDP` ist in Arduino-ESP32 3.x lediglich ein
`typedef` auf `NetworkUDP`, also ein reiner Socket-Wrapper ohne WLAN-Bezug.
Der KNX-Stack funktioniert deshalb **unverändert** über Ethernet.

### Verdrahtung

Vier Leitungen plus Versorgung. `SCS` ist der Chip-Select des W5500. `INT` und
`RST` sind optional und bleiben in allen Vorgaben unbeschaltet (−1): der
Treiber pollt, und der Reset des Moduls hängt am eigenen RC-Glied. Wer sie
verdrahtet, trägt die GPIO im Hardware-Profil unter `eth_irq` und `eth_rst`
ein – ohne Neubau. Was sie bringen, steht unter *Die optionalen Leitungen*.

| W5500 | GPIO |
| --- | --- |
| SCK | 12 |
| MISO | 13 |
| MOSI | 11 |
| SCS | 10 |
| INT | −1 |
| RST | −1 |

Ethernet ist in der Vorgabe aktiv.

`3V3` und `GND` gehen in allen Fällen an 3,3 V und Masse. Das Modul zieht beim
Link-Aufbau kurzzeitig deutlich über 100 mA – ein USB-Port am Entwicklungsboard
reicht dafür meist, ein schwacher LDO nicht.

**Wird der Chip nur sporadisch erkannt?** Ohne verdrahtete `RST`-Leitung
verlässt sich der W5500 auf seinen eigenen Power-on-Reset, und dessen PLL
braucht rund 50 ms. Beim Kaltstart kann das nach dem Punkt liegen, an dem der
ESP32 nachsieht. Die Firmware fragt das Versionsregister deshalb **sechsmal im
Abstand von 25 ms** ab und schreibt den zuletzt gelesenen Wert ins Protokoll:
`0x00`/`0xFF` heißt, dass niemand MISO treibt (Verdrahtung, Versorgung, falsche
Pins), jeder andere Wert deutet auf einen fremden Chip oder auf zu lange
Leitungen für den Takt.

Die Vorgaben stehen als `SBIP_ETH_*_PIN` in
[platformio.ini](platformio.ini) und lassen sich zur Laufzeit über das
Hardware-Profil überschreiben.

### Die optionalen Leitungen INT und RST

Das Gerät läuft ohne beide. Verdrahtet bringt jede etwas, das sich nicht
nachrüsten lässt, solange der Pin fehlt:

| Leitung | Ohne sie | Mit ihr |
| --- | --- | --- |
| `INT` | Der Treiber fragt den Chip alle 10 ms über SPI nach neuen Daten, also hundertmal je Sekunde, auch wenn nichts ankommt. | Der Chip meldet sich selbst. Weniger SPI-Verkehr, weniger CPU-Last, kürzere Verzögerung beim Empfang. |
| `RST` | Der W5500 wird nur durch sein eigenes RC-Glied zurückgesetzt, also beim Einschalten. Ein Neustart der Firmware allein setzt ihn **nicht** zurück – er behält seinen Zustand. | Die Firmware setzt ihn vor jeder Erkennung zurück: 2 ms auf Masse, dann 60 ms Wartezeit für die PLL. Der Start ist damit jedes Mal derselbe, auch nach einem Absturz. |

Der Reset läuft in [src/eth_interface.cpp](src/eth_interface.cpp) vor dem
Lesen des Versionsregisters. An den Treiber wird danach −1 übergeben: Der
Chip ist bereits zurückgesetzt, und ein zweiter Durchlauf kostete nur weitere
60 ms.

**Welche GPIO auf dem ESP32-S3-DevKitC-1**

| Signal | GPIO | Warum |
| --- | --- | --- |
| `INT` | **14** | liegt auf derselben Stiftleiste direkt neben `MISO` (13), keine Zweitaufgabe |
| `RST` | **7** | dieselbe Leiste, frei, kein Strapping-Pin (6 geht genauso) |

Nicht in Frage kommen 0, 3, 45 und 46 (Strapping), 19/20 (USB), 26–37 (Flash
und PSRAM), 38/48 (RGB-LED), 39–42 (JTAG), 43/44 (UART0) sowie die schon
belegten 4/5 (SB-Interface), 8/9 (I2C), 10–13 (SPI) und 17/18 (KNX-UART).

Beide Leitungen sind **low-aktiv**. `INT` betrifft im Treiber allein den
Empfang: Der Parameter heißt `int_gpio_num` und ersetzt das periodische
Abfragen des Empfangsstatus (`poll_period_ms`). Ob eine Verbindung besteht,
ermittelt der Treiber unabhängig davon über einen eigenen Zeitgeber – `INT`
ändert an der Link-Erkennung also nichts.

**Werden die Leitungen wirklich benutzt?** Ein Pin im Hardware-Profil ist
noch kein Beweis, dass er am Modul ankommt. Die Firmware prüft das beim Start
und schreibt das Ergebnis ins Protokoll:

* **RST** wird funktional geprüft. Der W5500 hat einen eigenen
  Power-on-Reset, ein falscher oder offener Pin sähe also genauso aus wie ein
  richtiger. Deshalb liest die Firmware das Versionsregister **während** die
  Leitung auf Masse liegt: Ein Chip im Reset darf nicht antworten. Tut er es
  doch, steht `ETH: RST on GPIO 7 does nothing` im Protokoll, sonst
  `ETH: RST on GPIO 7 works, chip was held in reset`. Kostet eine einzige
  SPI-Übertragung je Start.
* **INT** beweist sich selbst, sobald Daten ankommen. Mit gesetztem Pin
  schaltet der Treiber das Abfragen des Empfangs vollständig ab
  (`poll_period_ms` gilt nur ohne Interrupt). Kommt danach eine DHCP-Adresse
  zustande, kann kein Paket ohne die Leitung hereingekommen sein. Das
  Protokoll sagt beides: `ETH: INT on GPIO 14, receive polling off` beim
  Starten des Treibers und `ETH: INT on GPIO 14 works, frames arrive without
  polling`, sobald die Adresse da ist.

Bleibt die zweite INT-Zeile aus, während eine Adresse kommt, liegt ein
Widerspruch vor und die Meldung gehört ins Protokoll geschaut – ohne INT
gäbe es keine Adresse.

> **Beide ersetzen keine Fehlersuche im Netz.** Sie ändern nichts daran, ob
> ein DHCP-Server antwortet, und sie erkennen keinen Link, den der PHY nicht
> meldet. Kommt kein Link oder keine Adresse zustande, steht der Grund im
> Protokoll – siehe *Was im Protokoll steht*.

### Was im Protokoll steht

Die Link-Überwachung läuft alle zwei Sekunden und **in jedem Betriebsmodus**,
auch wenn das Gerät gerade über WLAN arbeitet. Nur so steht im Protokoll, ob
die verkabelte Seite jemals zurückkam.

| Zeile | Bedeutung |
| --- | --- |
| `ETH: W5500 found` | Das Versionsregister hat mit `0x04` geantwortet. |
| `ETH: RST on GPIO 7 works…` / `…does nothing` | Die Reset-Leitung wurde beim Start geprüft, siehe *Die optionalen Leitungen*. |
| `ETH: INT on GPIO 14, receive polling off` | Der Treiber läuft im Interrupt-Betrieb. |
| `ETH: INT on GPIO 14 works…` | Eine Adresse kam zustande, also arbeitet die Leitung. |
| `ETH: link up, 100 Mbit/s full duplex` | Der PHY meldet eine Verbindung. |
| `ETH: no address from DHCP` | Der Link stand, aber binnen 12 s kam beim Start keine Adresse. |
| `ETH: link up but still no address` | Dasselbe im laufenden Betrieb, nach 15 s. Kabel und PHY sind in Ordnung, die DHCP-Antwort fehlt. |
| `ETH: address 192.168.1.20` | Adresse per DHCP bezogen. |
| `ETH: address … (lease only …)` | Dasselbe, während das Gerät über WLAN arbeitet: Der Lease besteht, erreichbar ist das Gerät dort aber erst nach dem Neustart in den Ethernet-Betrieb. |
| `ETH: address gone`, `ETH: link lost` | Adresse beziehungsweise Verbindung weg. |

Die Standardroute übernimmt die Firmware nur, wenn Ethernet auch der genutzte
Anschluss ist. Sie im WLAN-Betrieb umzubiegen, würde dem KNX-Multicast-Socket
die Schnittstelle unter den Füßen wegziehen.

> **Ein Lease ist noch keine Erreichbarkeit.** Sobald die Leitung steht, holt
> der Treiber eine Adresse, unabhängig davon, worüber das Gerät gerade
> arbeitet. Ansprechbar ist es dort trotzdem nicht: Standardroute, mDNS und
> der KNX-Multicast-Socket hängen weiter am WLAN, und liegen beide
> Schnittstellen im selben Subnetz, wählt lwIP den Rückweg über die Route und
> nicht über die Schnittstelle, auf der die Anfrage ankam. Erst der Neustart
> in den Ethernet-Betrieb macht die Adresse nutzbar – dieselbe Adresse, denn
> der Lease wird dabei nur erneuert.

Der Treiber ist immer einkompiliert, damit sich Ethernet im Hardware-Profil
ein- und ausschalten lässt. Mit `-DSBIP_ETH_COMPILED=0` entfällt er vollständig (spart rund 40 KB), dann ist
Ethernet aber auch über die GUI nicht mehr aktivierbar.

### Wie die Erkennung funktioniert

[src/eth_interface.cpp](src/eth_interface.cpp) liest vor dem Treiberstart das
**Versionsregister** `VERSIONR` (0x0039) direkt über SPI. Es liefert auf jedem
W5500 konstant `0x04`.

Bewusst nicht einfach `ETH.begin()` aufrufen und den Rückgabewert auswerten:
Der Treiber schreibt bei fehlendem Chip eine Fehlerlawine ins Log und lässt
den SPI-Bus belegt. Ein einzelner Registerzugriff ist deterministisch, still
und kostet Mikrosekunden – erst das macht das Proben bei jedem Start auch auf
Geräten vertretbar, an denen nie Ethernet hängt.

### Ethernet hat Vorrang

Kommt der W5500 hoch, wird **WLAN gar nicht erst gestartet**. Zwei Gründe
jenseits der Stromersparnis:

1. `NetworkUDP::beginMulticast()` tritt der Gruppe mit
   `imr_interface = INADDR_ANY` bei – lwIP nimmt dafür das *Default-Interface*.
   Bei zwei aktiven Interfaces hinge es an Routing-Prioritäten, wo der
   KNX-Multicast landet. `ETH.setDefault()` macht die Sache eindeutig.
2. Bei funktionierender Kabelverbindung gibt es nichts einzurichten – der
   offene Provisionierungs-AP wäre nur zusätzliche Angriffsfläche.

**Die Wahl fällt einmal beim Start.** Ein später eingestecktes Kabel wird
nicht sofort übernommen; dafür sorgt die Ersatzverbindung unten.

### WLAN-Ersatzverbindung

Bis dahin galt: Fällt das Kabel aus, ist das Gerät bis zum nächsten Neustart
offline. `_ethMode` schaltete den WLAN-Watchdog dauerhaft ab, und das Funkteil
war ohnehin aus.

Der Haken **WLAN-Ersatzverbindung** auf der Startseite ändert das
(`POST /api/wifi/fallback`, Vorgabe **ein**). `NetManager::superviseFailover()`
vergleicht sekündlich Betriebsart und Wirklichkeit; weichen sie länger als
eine Minute voneinander ab, **startet das Gerät neu** – und `begin()` trifft
die Wahl dann anhand dessen, was wirklich da ist. Das gilt in beide
Richtungen: Kabel weg → WLAN, Kabel zurück → Ethernet.

**Warum ein Neustart und kein Umschalten im Betrieb?** Weil die
Entscheidungslogik in `begin()` die ist, die auf diesem Gerät erprobt ist, und
weil das Verschieben des Netif unter einem laufenden KNX-Multicast-Socket
genau das ist, woran diese Firmware zweimal gescheitert ist – einmal als
`could not join igmp: 125`, einmal als `InstructionFetchError` beim
Moduswechsel. Ein Gerät, dessen Netz gerade verschwunden ist, bedient
niemanden; fünf Sekunden Neustart kosten dagegen nichts.

Die Minute Karenz ist kein runder Wert: Sie liegt bewusst über den zwanzig
Sekunden, nach denen `HwConfig` das Profil für erprobt erklärt. Wäre sie
kürzer, würde ein flatterndes Kabel den Crash-Loop-Zähler hochzählen und
irgendwann das Hardware-Profil verwerfen.

Zwei Sperren:

* **Ohne gespeicherte Zugangsdaten** wird nicht umgeschaltet. Der Neustart
  landete sonst im Provisionierungs-AP – ein offener Access Point, weil jemand
  ein Kabel gezogen hat, ist keine Verbesserung.
* **Ohne erkannten W5500** lässt sich der Haken nicht abschalten; er ist dann
  gesetzt und gesperrt, mit entsprechendem Tooltip. Ohne Ethernet gäbe es
  nichts, wovon man ausweichen könnte – die Einstellung wäre nur ein Weg, sich
  auszusperren. `begin()` setzt sie zusätzlich zurück, falls die Platine später
  verschwindet.

**Was der Wechsel kostet:** eine neue IP-Adresse. Offene ETS-Tunnel reißen ab,
und wer die Schnittstelle im Projekt über die IP fest eingetragen hat, muss
sie neu zuweisen. Über die Entdeckung oder `<name>.local` gefunden, findet ETS
das Gerät von selbst wieder.

### Zwei Fallstricke, die dabei behoben wurden

**Reihenfolge.** `knxLink.begin()` aktiviert den Stack und legt dabei den
KNXnet/IP-Socket an. Der IGMP-Beitritt bindet sich an das Interface, das in
diesem Moment Default ist. Deshalb läuft `ethInterface.begin()` in
[src/main.cpp](src/main.cpp) **vor** dem KNX-Start.

**Mitgliedschaft erneuern.** Auch dann hat das Interface beim Stackstart noch
keine Adresse. `KnxLink::restartIpLayer()` schließt den Socket und öffnet ihn
neu, sobald die Verbindung wirklich steht. Das betrifft den WLAN-Pfad genauso
und war dort vorher nicht abgedeckt.

### IP-Meldung an ETS

`esp32_platform.cpp` des KNX-Stacks legt das Interface zur **Übersetzungszeit**
fest:

```cpp
#ifdef KNX_IP_LAN
    #define KNX_NETIF ETH
#else
    #define KNX_NETIF WiFi
#endif
```

Das erzwänge zwei Firmware-Varianten und liefe der automatischen Erkennung
zuwider. Die vier Zugriffsmethoden sind aber `virtual`, deshalb genügt eine
Ableitung in [src/knx_link.cpp](src/knx_link.cpp) – **kein Patch am Stack**.

Das ist nicht kosmetisch: Diese Werte landen in der HPAI von Search- und
Connect-Response. Würde die WLAN-Schnittstelle gemeldet, während das Gerät
über Ethernet läuft, bekäme ETS `0.0.0.0` – WLAN ist dann ja gar nicht
gestartet.

---

## SD-Karte (optional)

Ein SD-Steckplatz an einem **eigenen SPI-Bus** (SPI3), getrennt vom W5500.
Eingeschaltet wird er im Hardware-Profil. Bisher erkennt die Firmware die
Karte, hängt sie unter `/sd` ein und zeigt Typ und freien Platz; geschrieben
wird darauf nichts.

| Karte (SPI-Modus) | GPIO | Netz auf den Platinen `KNX_Router_2MU` |
| --- | --- | --- |
| CLK | 48 | `TOP_SCLK1`, über 33 Ω auf dem MCU-Board |
| DAT0 (MISO) | 15 | `TOP_MISO1` |
| CMD (MOSI) | 47 | `TOP_MOSI1` |
| DAT3 (CS) | 16 | `TOP_CE2` |

Die Pins sind voreingestellt, der Steckplatz selbst ist ab Werk **aus**:
GPIO 48 ist auf dem S3-DevKitC v1.0 die RGB-LED. Wer beides zugleich
einträgt, bekommt das Profil mit „GPIO 48 used by both sd_sck and rgb“
zurück. Auf dem Router hängen die LEDs an GPIO 42.

* **FAT32**, FAT16 geht auch. **exFAT liest das Gerät nicht** – so sind Karten
  ab 64 GB ab Werk formatiert, sie müssen vorher auf FAT32 umformatiert werden.
* Die Karte darf **im Betrieb** gesteckt und gezogen werden. Der Steckplatz
  braucht dafür keinen Kontakt zur Kartenerkennung, die Firmware fragt alle
  5 s nach.
* `sd_spi_mhz` ist der Takt nach dem Initialisieren, Vorgabe 20, höchstens 25.
  Bei langen Leitungen herabsetzen.

Was unter `sd` in `/api/status` steht:

| `state` | Bedeutung |
| --- | --- |
| `disabled` | im Hardware-Profil abgeschaltet |
| `absent` | keine Karte |
| `mounted` | eingehängt, dazu `type`, `size_mib`, `total_mib`, `free_mib` |
| `no_fat` | die Karte funktioniert, trägt aber kein FAT-Dateisystem |
| `error` | es antwortet etwas, aber nicht fehlerfrei – Verdrahtung oder Takt |
| `failed` | Bus oder Task ließen sich nicht starten |

Bei `no_fat` und `error` versucht es die Firmware jede Minute erneut.

> **Warum nicht `SD.begin()`?** Findet es kein FAT, gibt der Arduino-Core 3.2.1
> die Struktur des Dateisystems frei und meldet sie erst danach bei FatFs ab,
> das dabei in den freigegebenen Speicher schreibt. Eine exFAT-Karte würde so
> bei jedem Versuch den Heap beschädigen. [src/sd_card.cpp](src/sd_card.cpp)
> nimmt deshalb dieselben Bausteine in der richtigen Reihenfolge.

---

## Architektur

| Datei | Aufgabe |
| --- | --- |
| [src/main.cpp](src/main.cpp) | Startreihenfolge, Hauptschleife |
| [src/hw_config.cpp](src/hw_config.cpp) | Hardware-Profil, Validierung, Failsafe |
| [src/knx_link.cpp](src/knx_link.cpp) | KNX-Stack, TP-Link-Überwachung, Statistik |
| [src/net_manager.cpp](src/net_manager.cpp) | WLAN, AP, Captive Portal |
| [src/net_guard.cpp](src/net_guard.cpp) | Öffentliche IP-Adressen abweisen |
| [src/button_service.cpp](src/button_service.cpp) | Taster entprellen, Druckdauer, Funktionen |
| [src/status_led.cpp](src/status_led.cpp) | LEDs, einfach und adressierbar |
| [src/eth_interface.cpp](src/eth_interface.cpp) | W5500-Erkennung und Link-Überwachung |
| [src/time_service.cpp](src/time_service.cpp) | Zeitquellen, DPT-Kodierung, Sendeplan |
| [src/rv3028.cpp](src/rv3028.cpp) | Treiber für die optionale RTC |
| [src/sd_card.cpp](src/sd_card.cpp) | Optionale SD-Karte: erkennen, einhängen, Zustand |
| [src/web_server.cpp](src/web_server.cpp) | Dashboard und REST-API |
| [src/ota_service.cpp](src/ota_service.cpp) | Firmware-Update, Rollback-Freigabe |
| [src/fw_hash.cpp](src/fw_hash.cpp) | SHA-256 über den Firmware-Datenstrom |
| [src/fw_signature.cpp](src/fw_signature.cpp) | Signatur einer Firmware prüfen |
| [src/improv_service.cpp](src/improv_service.cpp) | Improv-Provisionierung |
| [src/json_util.cpp](src/json_util.cpp) | JSON-Escaping und Mini-Parser |
| [src/log_buffer.cpp](src/log_buffer.cpp) | Ringpuffer für das serielle Protokoll |

### Nebenläufigkeit

Der `ESPAsyncWebServer` läuft im `async_tcp`-Task, der KNX-Stack im
`loop()`-Task. Beide Regeln sind nicht optional:

1. **Der KNX-Stack wird nie aus einem Web-Handler heraus verändert.**
   `/api/progmode` setzt nur ein Flag, `KnxLink::loop()` wendet es an. Ebenso
   `/api/time/set`, `/api/time/send` und `/api/time/storage` – sie schreiben
   sonst die RTC über I2C und senden Telegramme aus dem falschen Task.
2. **Kein blockierender Aufruf im Web-Handler.** WLAN-Scan und HTTPS-Download
   laufen asynchron bzw. in eigenen Tasks; ein blockierender Aufruf friert
   sämtliche HTTP- und TCP-Callbacks ein.

### Zur Frage nach dem zweiten Kern

Ein zweiter Kern hilft **nicht**, um ein zweites KNX-Gerät (etwa das OpenKNX-
Logikmodul) parallel laufen zu lassen:

* `MASK_VERSION` ist ein Compile-Zeit-Define. `bau091A.cpp` beginnt mit
  `#if MASK_VERSION == 0x091A` – pro Firmware-Image wird genau eine BAU-Klasse
  übersetzt. Zwei Masken in einem Binary gibt es nicht, unabhängig von der
  Kernanzahl.
* Der Stack greift an mehreren Stellen auf die globale `knx`-Instanz zu
  (z. B. `ip_data_link_layer.cpp` → `knx.progMode()`). Zwei Instanzen würden
  kollidieren.
* Beide Kerne teilen sich Flash und RAM. Ein zweiter Kern liefert Rechenzeit –
  und Rechenzeit war nie der Engpass.

Wofür ein zweiter Kern **sehr wohl** taugt: den KNX-Stack von dem Kern
wegzuziehen, auf dem WLAN und AsyncTCP laufen. Das reduziert Jitter im
UART-Empfangspfad. OpenKNX macht das über `OPENKNX_DUALCORE`. Hier ist es
nicht nötig, weil das SB-Interface das gesamte zeitkritische Bit-Timing selbst
erledigt.

### TP-Link-Überwachung

Der KNX-Stack pollt den TP-UART sekündlich mit `U_State.req` und `U_SetAddress`
und erklärt die Verbindung nach 5 s ohne Antwort für tot – ab dann verwirft er
jedes `L_Data.req` stillschweigend. Er erholt sich zwar von selbst, sobald
wieder Bytes eintreffen, aber nach einem Reset des SB-Interface ist der Zustand
beider Seiten inkonsistent. `KnxLink::superviseTpLink()` stößt deshalb alle
10 s einen erneuten Reset-Handshake an, solange `isConnected()` false ist.

### Buslast

Die Anzeige ist ein **Indikator, keine Messung**. Der Stack meldet Frames, nicht
Bytes; die Rechnung nimmt 50 Frames/s als 100 % an (TP1 mit 9600 bit/s und
minimalen L_Data-Frames). Lange Frames verfälschen den Wert nach unten.

### CPU-Last

FreeRTOS führt je Task einen Laufzeitzähler, gespeist aus `esp_timer`. Der
Idle-Task eines Kerns sammelt genau die Zeit, in der dieser Kern nichts zu tun
hatte – die Last ist also das, was vom Sekundenfenster übrig bleibt.

Der Zähler ist auf 32 Bit gekürzt und läuft alle ~71 Minuten über. Alle Werte
hier sind Differenzen zweier Messungen im Sekundenabstand, und vorzeichenlose
Arithmetik trägt das von allein über den Überlauf.

**Für Kern 1 gibt es diesen Wert nicht.** Die Arduino-Hauptschleife ist dorthin
gebunden und pollt, ohne je zu blockieren; der Idle-Task von Kern 1 kommt damit
nie an die Reihe, und die Rechnung oben liefert dauerhaft 100 %. Das ist keine
Messfehlfunktion – der Kern *ist* zu 100 % belegt –, sagt aber nichts darüber
aus, wie viel davon Arbeit war. Ein Bremsen der Schleife verbietet sich: der
TP-UART erwartet die Quittung eines adressierten Telegramms innerhalb weniger
Millisekunden, ein `delay(1)` je Durchlauf gefährdet dieses Fenster.

### Hauptschleifen-Last

Deshalb misst `CpuLoad::pass()` die Schleife selbst. Jeder Durchlauf von
`loop()` stempelt einen Zeitpunkt; über ein Sekundenfenster ergeben sich
Anzahl, Gesamtdauer und der kürzeste Durchlauf.

Der **kürzeste Durchlauf ist der Preis des Pollens** – das, was ein Durchlauf
kostet, der nichts zu tun findet. Nur was die übrigen Durchläufe darüber hinaus
brauchen, zählt als Arbeit:

```
Last = (Gesamtdauer − Durchläufe × kürzester Durchlauf) / Gesamtdauer
```

Ohne Telegramme und ohne Zugriffe geht der Wert damit gegen null, und er steigt,
je mehr echte Arbeit die Schleife bekommt. Preemption durch andere Tasks auf
demselben Kern fällt mit hinein – zu Recht, sie kostet die Schleife dieselbe
Zeit.

Daneben steht der **längste Durchlauf** seit dem letzten Zurücksetzen. Für ein
pollendes Gerät ist das die eigentliche Gesundheitszahl: er begrenzt, wie
schnell ein Telegramm bedient werden kann.

Grenze des Verfahrens: unter Volllast gibt es keinen leerlaufenden Durchlauf
mehr, der Bezugspunkt wandert nach oben und der Wert bleibt unter dem wahren.
Nach oben ist die Anzeige also konservativ, nie zu optimistisch.

Einkern-Varianten (C3, C6) zeigen nur einen Kernbalken; die Kernanzahl kommt aus
`CONFIG_FREERTOS_NUMBER_OF_CORES`, nicht aus dem Chiptyp – ein Dual-Core kann
per Konfiguration unicore laufen. Die Hauptschleifen-Last gibt es unabhängig
davon.

### Spitzenwertmarker

Jeder Auslastungsbalken trägt einen zweiten, schmalen Strich: den höchsten
Wert seit dem letzten Zurücksetzen. Die Zahl daneben nennt ihn ebenfalls, denn
ein 2-px-Strich auf einem 6-px-Balken ist zum Ablesen zu grob.

Buslast und CPU haben je einen eigenen Knopf – die eine Zahl beobachtet man beim
Suchen nach einem Telegrammsturm, die andere beim Nachladen der Weboberfläche,
und dafür will man nicht jedes Mal beide verlieren. Damit die Marker trotzdem
lesbar bleiben, steht hinter jedem Höchstwert die Zeit, für die er gilt.
`POST /api/peaks/reset` ohne `scope` löscht weiterhin beide. Der erste
Messzyklus nach dem Start wird verworfen; sonst stünde die Startlast für den
Rest der Laufzeit im Marker.

### Betriebsstunden

Die **Laufzeit** auf der Startseite ist die Zeit seit dem letzten Start und
sagt nichts darüber, wie lange das Gerät schon in Betrieb ist. Dafür zählt
[src/hour_meter.cpp](src/hour_meter.cpp) getrennt weiter, zusammen mit der
Anzahl der Starts. Beides setzt nur `POST /api/hours/reset` zurück.

Zwei Ablagen, und erst die Aufteilung macht beide billig:

| Ablage | Inhalt | Wie oft geschrieben |
|---|---|---|
| RV-3028 User-RAM, Byte 0 | Stunden seit dem letzten Abgleich | stündlich |
| NVS im Flash | die Gesamtsumme | alle 10 Tage und bei jedem Start |

Das User-RAM an Register 0x1F ist **echtes RAM** – von derselben Pufferquelle
gehalten wie die Uhr, ohne Schreibgrenze und ohne messbare Schreibdauer. Ein
Byte reicht, weil dort nur die Stunden seit dem letzten Abgleich stehen; **Byte
1 bleibt frei** für spätere Zwecke.

Der Abgleich alle 240 Stunden ergibt über dreißig Jahre rund **1100
Schreibvorgänge** im Flash. Das ist der Punkt: Nicht das Medium war das
Problem, sondern der Takt. Ein Viertelstundentakt kostete 35 000 Zugriffe im
Jahr, ein Zehntagestakt kostet 36.

Fällt die Pufferquelle aus, gehen höchstens die zehn Tage seit dem letzten
Abgleich verloren – nicht der ganze Zählerstand. Beim Start wird zusätzlich
sofort abgeglichen: Was das RAM über den Neustart getragen hat, steht damit
dauerhaft, und ab da kann eine leere Stützzelle nur noch die Stunden danach
kosten.

#### Neue RTC, leere Stützzelle

Der Inhalt des User-RAM ist nach einem vollständigen Spannungsverlust **nicht
definiert**. Läse das Gerät dort 0xFF und rechnete es dazu, käme bei jedem
Neustart ein Zuschlag von 255 Stunden heraus. Zwei Prüfungen schließen das aus:

* Das **Power-on-Reset-Flag** des Chips. Es wird gesetzt, sobald die Versorgung
  einschließlich Puffer unter die Betriebsschwelle fiel, und erst durch
  Schreiben der Uhr gelöscht – dasselbe Flag, an dem `timeValid()` die
  Glaubwürdigkeit der Uhrzeit festmacht.
* Ein Wert **über dem Abgleichsintervall**. Mehr als 240 kann dort im
  Normalbetrieb nicht stehen, weil genau bei 240 abgeglichen wird.

Trifft eines davon zu, wird der RAM-Inhalt verworfen und das Byte auf null
gesetzt; das Protokoll nennt den Grund. Der im NVS gespeicherte Stand bleibt
dabei **unangetastet** – `flush()` schreibt nur, wenn es tatsächlich etwas zu
übertragen gibt. Eine neue RTC oder eine leere Zelle kostet also die Stunden
seit dem letzten Abgleich, nie den Zählerstand selbst.

Das **EEPROM des RV-3028** (43 Byte neben dem RAM) wäre die dritte
Möglichkeit, bringt hier aber nichts: Bei rund 1100 Schreibvorgängen liegen
Flash und EEPROM beide weit innerhalb ihrer etwa 100 000 Zyklen, und das
EEPROM kostet zusätzlich eine blockierende I2C-Sequenz von etwa 10 ms je
Schreibvorgang. Es hätte genau einen Vorteil – der Zählerstand bliebe an der
RTC hängen statt am ESP32, überlebte also einen Tausch des Rechners statt
eines Tauschs der Uhr.

**Ohne RTC steht dort „nicht verfügbar"**, mit dem Hinweis *Keine RTC
vorhanden.* als Tooltip. Die angebrochene Stunde bräuchte sonst einen Platz,
den ein Neustart nicht löscht, und den gibt es ohne gepufferte Uhr nicht.

---

## Grenzen gegenüber einem NCN5130-Gateway

Diese Punkte folgen aus der Emulation, nicht aus dieser Firmware:

* **Keine Transceiver-Telemetrie.** V20V, VDD2, VBUS, VFILT, XTAL und
  Thermal-Warning existieren beim LPC1115 nicht. Das Dashboard zeigt
  stattdessen den Verbindungszustand und die Frame-Zähler.
* **Extended Frames bis 263 Oktette erst ab Emulator 0.14** (APDU 254, wie ein
  NCN5130; der Router nutzt davon 253, siehe oben). 0.10 bis 0.13 senden bis
  64 Oktette, also APDU 55. Ein Rahmen von 263 Oktetten belegt den Bus rund
  360 ms. Quittiert niemand, wiederholt sblib ihn dreimal; ab etwa 75
  Oktetten passt das nicht mehr in den Bestätigungs-Timeout des Emulators
  (400 ms + 0,5 ms je Oktett über 23), er bestätigt dann negativ – wie ein
  echter TP-UART für einen unquittierten Rahmen, nur bevor die Wiederholungen
  durch sind. Gemessen 2026-11-07: Gruppentelegramme ohne Empfänger bis 74
  Oktette positiv, ab 75 negativ.
* **`L_Data.con` ist immer positiv.** sblib gibt das Sendeergebnis nicht heraus
  und wiederholt intern bereits bei NACK und BUSY.
* **ACK erfolgt autonom.** Das SB-Interface quittiert jedes empfangene
  Telegramm selbst, weil das ACK-Zeitfenster (~1,4 ms) keinen UART-Roundtrip
  zulässt. Folge: ETS erkennt „Gerät nicht vorhanden" nicht mehr zuverlässig,
  wenn nur dieses Interface an der Linie hängt.

Details siehe [../TPUART2-Emu/README.md](../TPUART2-Emu/README.md).

---

## Online-Update aktivieren

Die Manifest-URL steht im **Hardware-Profil** (`update_url`) und ist im
Bearbeiten-Dialog änderbar – ohne Neubau und ohne Neustart. `UPDATE_MANIFEST_URL`
in [include/interface_config.h](include/interface_config.h) ist nur noch die
Vorgabe für ein Gerät, das nie konfiguriert wurde; sie ist leer, das
Online-Update also ab Werk deaktiviert. Der Datei-Upload funktioniert
unabhängig davon.

Dass die URL im Profil liegt und nicht in einem eigenen Namensraum, hat einen
praktischen Grund: Das Profil ist das eine Dokument, das sich exportieren und
auf das nächste Gerät übertragen lässt. Geprüft wird sie wie jedes andere
Feld – leer oder mit `https://` beginnend, druckbares ASCII ohne Leerzeichen.
HTTPS ist keine Vorliebe, sondern Bedingung: der Update-Client ist ein
`WiFiClientSecure`.

Zum Aktivieren eine HTTPS-URL auf ein Manifest dieser Form eintragen:

```json
{
  "version": "0.3.0",
  "ota": {
    "ESP32-S3": { "path": "firmware_esp32s3.bin", "sha256": "…" }
  }
}
```

Der Schlüssel ergibt sich aus `UPDATE_CHIP_KEY` in
[src/ota_service.cpp](src/ota_service.cpp) und ist für jede Chip-Variante
eigenständig – ein Image für das falsche Ziel würde sonst heruntergeladen und
erst beim Booten scheitern.

Das fertige Manifest samt signiertem Image erzeugt
[scripts/release.py](#release-bauen-und-signieren). Fehlt `sha256` oder ist es
kein gültiger 64-stelliger Hex-Wert, wird das Update **abgelehnt**. Ein
ungeprüfter Download wäre schlechter als keiner.

Die Binärdateien werden relativ zum Manifest aufgelöst. Das Zertifikat des
Servers wird **nicht** geprüft (`setInsecure()`). Dass die Firmware echt ist,
sichert ihre [Signatur](#signatur): Ohne eine gültige wird nichts installiert.

### Firmware für das SB-Interface

Daneben steht `lpc_url` (Define `LPC_MANIFEST_URL`) mit einem eigenen Block im
selben Format:

```json
{
  "version": "1.0.3",
  "lpc": {
    "LPC1115": { "path": "tpuart2emu.hex", "sha256": "…" }
  }
}
```

Der Schlüssel kommt aus `LPC_MANIFEST_KEY`. Beide URLs dürfen auf **dieselbe
Datei** zeigen – `ota` und `lpc` sind verschiedene Blöcke. Eigene URLs sind
trotzdem die Vorgabe: Der Emulator liegt in einem anderen Repository und
veröffentlicht in eigenem Takt.

**Es ist bewusst kein Update-*Check*.** `POST /api/lpc/fetch` holt die Datei,
prüft ihre SHA-256-Summe und legt sie in denselben Zwischenpuffer, den ein
Upload füllt; geschrieben wird sie erst mit `POST /api/lpc/write`. Ein
Versionsvergleich wäre gelogen: Der TP-UART-2-Emulator kennt **keinen
Versionsbefehl**, der Bootlader kann nur sagen, ob überhaupt ein startfähiges
Programm im Flash steht. Das Dashboard nennt deshalb nur, was das Manifest
anbietet, und überlässt die Entscheidung dem Menschen.

Der Download läuft auf einer eigenen Task mit 10 KiB Stack, nicht auf der
ISP-Task: TLS braucht den Platz, und diese hier blockiert an Sockets statt an
UART-Timing. Der Strom geht Byte für Byte durch `uploadData()`, also durch
denselben Parser wie eine hochgeladene Datei – Intel-Hex und Binär
funktionieren hier wie dort.

### Firmware für das SB-Interface

Daneben steht `lpc_url` (Define `LPC_MANIFEST_URL`) mit einem eigenen Block im
selben Format:

```json
{
  "version": "1.0.3",
  "lpc": {
    "LPC1115": { "path": "tpuart2emu.hex", "sha256": "…" }
  }
}
```

Der Schlüssel kommt aus `LPC_MANIFEST_KEY`. Beide URLs dürfen auf **dieselbe
Datei** zeigen – `ota` und `lpc` sind verschiedene Blöcke. Eigene URLs sind
trotzdem die Vorgabe: Der Emulator liegt in einem anderen Repository und
veröffentlicht in eigenem Takt.

**Es ist bewusst kein Update-*Check*.** `POST /api/lpc/fetch` holt die Datei,
prüft ihre SHA-256-Summe und legt sie in denselben Zwischenpuffer, den ein
Upload füllt; geschrieben wird sie erst mit `POST /api/lpc/write`. Ein
Versionsvergleich wäre gelogen: Der TP-UART-2-Emulator kennt **keinen
Versionsbefehl**, der Bootlader kann nur sagen, ob überhaupt ein startfähiges
Programm im Flash steht. Das Dashboard nennt deshalb nur, was das Manifest
anbietet, und überlässt die Entscheidung dem Menschen.

Der Download läuft auf einer eigenen Task mit 10 KiB Stack, nicht auf der
ISP-Task: TLS braucht den Platz, und diese hier blockiert an Sockets statt an
UART-Timing. Der Strom geht Byte für Byte durch `uploadData()`, also durch
denselben Parser wie eine hochgeladene Datei – Intel-Hex und Binär
funktionieren hier wie dort.

### Dieselbe Datei für die LPC-Firmware?

Dasselbe Manifest, ja – aber ein eigener Zweig darin, nicht der `ota`-Block.
Die beiden Downloads haben nichts gemeinsam außer dem Transport:

| | ESP32 | LPC1115 |
|---|---|---|
| Ziel | eigene App-Partition | Flash über ISP-UART |
| Auswahl | `UPDATE_CHIP_KEY` je ESP32-Variante | eine Datei für alle |
| Version | `FIRMWARE_VERSION` vergleichbar | **nicht auslesbar** |
| Größe | ~1,6 MB | ~30 KB |
| Format | rohes Image | Intel-Hex oder binär |

Der entscheidende Punkt steht in der dritten Zeile: Der TP-UART-2-Emulator hat
**keinen Versionsbefehl**, und der Bootlader kann nur sagen, ob überhaupt ein
startfähiges Programm im Flash steht. Ein automatischer Vergleich „ist die
angebotene Version neuer als die geflashte“ ist damit unmöglich – anders als
beim ESP32, wo genau dieser Vergleich das ganze Verfahren trägt.

Ein LPC-Zweig wäre also kein Update-Check, sondern ein bequemerer Dateiwahl-
Dialog: Datei holen, SHA-256 prüfen, schreiben, verifizieren – auf Ansage,
nicht automatisch. Sinnvoll strukturiert:

```json
{
  "version": "0.3.0",
  "ota": { "ESP32-S3": { "path": "firmware_esp32s3.bin", "sha256": "…" } },
  "lpc": { "version": "2.0",
           "path": "tpuart2_emu.hex",
           "sha256": "…" }
}
```

Getrennte Dateien bräuchte es nur, wenn die LPC-Firmware aus einem anderen
Repository käme und dort ihren eigenen Veröffentlichungstakt hätte – was beim
Selfbus-Baukasten durchaus der Fall ist. Dann eine zweite URL neben
`update_url`, gleiches Format, gleicher Prüfweg.

---

## Was am KNX-Stack geändert wird

Die Bibliothek wird beim Bauen gepatcht. Ein Teil davon ist auf dieses Produkt
zugeschnitten, ein anderer sind Fehler, die jeden treffen, der den Stack als
KNXnet/IP-Schnittstelle betreibt.

[KNXSTACK.md](KNXSTACK.md) trennt beides, hält die Belege fest und beschreibt
die Befunde – darunter fünf in der Data-Secure-Umsetzung des Stacks – in einer
Form, aus der sich ohne weitere Arbeit Issues machen lassen. Für sechs davon liegen fertige, gegen den unveränderten Master geprüfte
Patches in [upstream/](upstream/).

---

## Lizenz und verwendete Komponenten

Diese Firmware steht unter der **GPL-3.0**
([Lizenztext](https://github.com/jelli123/IP-Interface-ESP32?tab=GPL-3.0-1-ov-file)).
Das ist keine freie Wahl: der KNX-Stack ist selbst GPL-3.0, und ein damit
gelinktes Werk kann nur unter derselben Lizenz weitergegeben werden.

| Komponente | Lizenz | Nachweis |
|---|---|---|
| [thelsing/knx](https://github.com/thelsing/knx) | GPL-3.0 | `.pio/libdeps/*/knx/LICENSE` |
| [ESPAsyncWebServer](https://github.com/ESP32Async/ESPAsyncWebServer) | LGPL-3.0 | `library.properties` → `license=LGPL-3.0` |
| [AsyncTCP](https://github.com/ESP32Async/AsyncTCP) | LGPL-3.0 | `library.properties` → `license=LGPL-3.0` |
| [Improv-WiFi-Library](https://github.com/jnthas/Improv-WiFi-Library) | MIT | `LICENSE` |
| [Arduino-ESP32](https://github.com/espressif/arduino-esp32) | LGPL-2.1-or-later | `framework-arduinoespressif32/package.json` |
| [ESP-IDF](https://github.com/espressif/esp-idf) | Apache-2.0 | `docs/en/COPYRIGHT.rst` |
| [FreeRTOS-Kernel](https://github.com/FreeRTOS/FreeRTOS-Kernel) | MIT | Quelltextköpfe in `components/freertos` |
| [lwIP](https://savannah.nongnu.org/projects/lwip/) | BSD-3-Clause | ESP-IDF `COPYRIGHT.rst` |
| [Mbed TLS](https://github.com/Mbed-TLS/mbedtls) | Apache-2.0 | ESP-IDF `COPYRIGHT.rst` |

Alle sind mit der GPL-3.0 vereinbar:

* **Apache-2.0 → GPL-3.0** ist einseitig verträglich. Die FSF führt die
  Apache-2.0 ausdrücklich als GPLv3-kompatibel; die Unverträglichkeit betrifft
  nur die **GPLv2**, weil deren Text die Patentklauseln der Apache-2.0 als
  zusätzliche Einschränkung liest. Für ESP-IDF und Mbed TLS ist das die
  einzige relevante Frage.
* **LGPL-2.1-or-later** (Arduino-ESP32) darf über die „or later“-Klausel als
  LGPL-3.0 verwendet und damit in ein GPL-3.0-Werk übernommen werden.
* **LGPL-3.0** (ESPAsyncWebServer, AsyncTCP) geht ohne Umweg in GPL-3.0 auf.
* **MIT** und **BSD-3-Clause** sind permissiv und verlangen nur die
  Weitergabe ihres Lizenzhinweises.

Die Namensnennung leisten der Info-Dialog des Dashboards und diese Tabelle.
Den vollständigen Lizenztext liefert jede Komponente in ihrem eigenen
Quelltextarchiv mit; er wird hier nicht dupliziert.
