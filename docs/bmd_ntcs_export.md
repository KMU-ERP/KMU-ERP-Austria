# BMD-NTCS-Export – Einrichtung und Betrieb

Stand: 15.10.2026

Das Modul `BMD Export` erzeugt aus eingereichten Sales und Purchase Invoices eine BMD-konforme `buchungen.csv` und ein flaches Transport-ZIP mit den referenzierten Belegen. Fachliche Grundlage sind die BMD-Onlinehilfe „Buchungen importieren“ und das offizielle Gesamtbeispiel 2026.

Die Anleitung ist auch direkt im Desk verfügbar: In der linken Navigation des Moduls `BMD Export` stehen Startseite, Export-Assistent, Export-Batches, Einstellungen und Hilfe direkt zur Auswahl. Die Kapitelnavigation innerhalb der Hilfe führt zu Einrichtung, Mappings, Dateinamen, Export, BMD-Import und Fehlerbehebung. Assistent, Einstellungen und Batches besitzen ebenfalls einen Hilfe-Button.

## Oberfläche und Sprache

Alle BMD-Formulare verwenden ein gemeinsames responsives Kartendesign. Die linke Modulnavigation zeigt für Assistent, Exportläufe, Einstellungen, Hilfe, Profile, Konten, Zuordnungen und Prüfbericht jeweils ein eigenes Symbol. Kurze Hilfetexte unter den Konfigurationsfeldern erläutern Zweck und Auswirkung der Einstellung.

Sobald mindestens eine Company aktive `BMD Export Settings` besitzt, erscheint BMD links unter Quality. Im neuen Desk öffnet das Symbol die BMD-Modulnavigation daneben innerhalb von ERPNext. Im klassischen Desk steht der BMD-Workspace an derselben Position zur Verfügung. Der globale Schalter `Show BMD Export on Desk` in `BMD Module Settings` kann den Eintrag ausblenden. Änderungen an diesen Einstellungen gelten nach dem Neuladen des Desks; die BMD-Rollen und Modulberechtigungen werden weiterhin berücksichtigt.

Die Quellsprache und Standardsprache des Moduls ist Englisch. Ist beim ERPNext-Benutzer im Feld `Language` Deutsch (`de`) ausgewählt, übersetzt Frappe Navigation, Formulare, Auswahlwerte, Hilfe, Aktionen und BMD-Fehlermeldungen automatisch ins Deutsche. Nach einer Sprachänderung muss der Desk neu geladen werden.

## Installation

```sh
cd /workspace/development/development/frappe-bench
bench --site <site> migrate
bench build --app kmu_erp_austria
```

`migrate` legt das Modul, die Rollen `BMD Export User` und `BMD Export Manager`, alle DocTypes, Page, Report, Workspace und das unveränderliche Standardprofil `BMD NTCS Standard` idempotent an.

## Steuerkonfiguration in ERPNext

Bei der Neuinstallation, beim Update mit `bench migrate` und beim Speichern einer österreichischen Company wird die Steuerkonfiguration automatisch eingerichtet. Dafür ist kein zusätzlicher Einrichtungsbefehl nötig. Die Steuern berechnet weiterhin ERPNext: Native `Tax Rule`-Datensätze wählen die Belegvorlage aus; Artikelsteuervorlagen enthalten nur Abweichungen von deren Standardsätzen.

Die Vorlagennamen benennen die steuerliche Behandlung. Verkaufs- und Einkaufsvorlagen liegen weiterhin in den getrennten ERPNext-DocTypes; zusätzliche Wörter wie „Verkauf“ und „Einkauf“ sind deshalb nicht Teil des Titels. Jede Vorlage gehört zu einer Company, deren Kürzel ERPNext an den Datensatznamen anhängt. Steuerkategorien werden nicht benötigt.

| Verkaufsvorlage | Einkaufsvorlage | Behandlung |
| --- | --- | --- |
| Österreich – Umsatzsteuer | Österreich – Vorsteuer | Österreichische Steuer, Standardsatz 20 % |
| Deutschland – OSS | Deutschland – Ausländische Umsatzsteuer | Bestätigter OSS-Fernverkauf beziehungsweise deutsche Steuer auf einer Lieferantenrechnung, Standardsatz 19 % |
| EU – Steuerfreie Warenlieferung | EU – Innergemeinschaftlicher Erwerb | Steuerfreie EU-Lieferung beziehungsweise Erwerbsteuer und Vorsteuer |
| EU – Dienstleistungen Reverse Charge | EU – Dienstleistungen Reverse Charge | Bestätigte grenzüberschreitende EU-Dienstleistung |
| — | Reverse Charge – Steuerschuldübernahme | Bestätigter Reverse-Charge-Einkauf |

Die Sätze in dieser Tabelle sind Vorlagenstandards. Abweichende Artikelsteuersätze werden weiterhin am Artikel gepflegt. Insbesondere ist ausländische Umsatzsteuer nicht automatisch als österreichische Vorsteuer abzugsfähig.

Unveränderte bisherige App-Vorlagen werden über die native Frappe-Umbenennung auf die neuen Namen umgestellt. Dabei werden bestehende Link-Verweise mitgeführt; Belege werden weder neu gespeichert noch steuerlich neu berechnet. Individuell geänderte Altvorlagen und bereits vorhandene Zielnamen werden nicht zusammengeführt oder überschrieben.

### Artikel und abweichende Steuersätze

Als neutrale Artikelgruppe steht `Allgemein` bereit. In der neuen Standardkonfiguration bestimmt die Artikelgruppe den Steuersatz nicht mehr. Standardartikel mit 20 % in Österreich und 19 % in Deutschland benötigen keine Artikelsteuervorlage. Nur eine fachlich bestätigte Abweichung wird am Artikel als gemeinsame, kategoriefreie Artikelsteuervorlage hinterlegt; getrennte Verkaufs- und Einkaufsprofile sind dafür nicht nötig.

Sieben Ausnahmeprofile werden bereitgestellt:

| Artikelsteuervorlage | Österreich | Deutschland |
| --- | --- | --- |
| Österreich 4,9% / Deutschland 7% | 4,9 % | 7 % |
| Österreich 10% / Deutschland 7% | 10 % | 7 % |
| Österreich 10% | 10 % | 19 % |
| Österreich 13% / Deutschland 7% | 13 % | 7 % |
| Österreich 13% | 13 % | 19 % |
| Deutschland 7% | 20 % | 7 % |
| Österreich 0% / Deutschland 0% | 0 % | 0 % |

Die gemeinsame Vorlage enthält die passenden Kontenabweichungen für beide Belegarten. Welche Konten tatsächlich am Beleg teilnehmen, bestimmt seine Belegsteuervorlage. Deshalb wird in `Accounts Settings` die Option `Automatically add Taxes and Charges from Item Tax Template` bei der Einrichtung deaktiviert. Solange die gemeinsame Konfiguration aktiv ist, darf diese Option nicht wieder eingeschaltet werden.

### Kunden- und Lieferantengruppen: automatische Standardfälle

Die Zusatzfelder `kmu_eu_tax_treatment` bleiben entfernt. Stattdessen verwendet die App ausschließlich native Kunden-/Lieferantengruppen, Adressen und `Tax Rule`-Datensätze für die Vorbelegung. Die eigentliche Berechnung übernimmt ERPNext. Im Kunden-/Lieferantenstamm wird die Gruppe bewusst ausgewählt; ein Land, eine vorhandene UID oder der ERPNext-Typ „Company“/„Individual“ ändern die Gruppe nicht automatisch.

| Gruppe | Automatische Auswahl bei passendem Adressland |
| --- | --- |
| Privatkunden | Österreich bei österreichischer Rechnungsadresse; Ausland nach geprüftem Belegfall manuell |
| Privatkunden – Warenversand | Österreich bei österreichischer Lieferung; Deutschland – OSS bei deutscher Lieferadresse und aktivierter Company-Freigabe „OSS für Deutschland verwenden“ |
| Geschäftskunden | Österreich bei österreichischer Rechnungsadresse; Auslandsbehandlung manuell |
| Geschäftskunden – Waren | Österreich bei österreichischer Lieferung; EU – Steuerfreie Warenlieferung bei Lieferung in einen anderen EU-Mitgliedstaat |
| Geschäftskunden – Dienstleistungen | EU – Dienstleistungen Reverse Charge bei Rechnungsadresse in einem anderen EU-Mitgliedstaat |
| Lieferanten – Waren | Österreich bei österreichischer Rechnungsadresse; EU – Innergemeinschaftlicher Erwerb bei Rechnungsadresse in einem anderen EU-Mitgliedstaat |
| Lieferanten – Dienstleistungen | Österreich bei österreichischer Rechnungsadresse; EU – Dienstleistungen Reverse Charge bei Rechnungsadresse in einem anderen EU-Mitgliedstaat |
| Lieferanten – Sonderfälle | Österreich bei österreichischer Rechnungsadresse; abweichende Behandlung am Beleg auswählen |

Die Waren-/Dienstleistungsgruppen stehen für einen **fachlich bestätigten üblichen Geschäftsfall**. Sie können nicht feststellen, ob ein einzelner Umsatz tatsächlich die Voraussetzungen erfüllt. UID, Warenbewegung, Leistungsort, Befreiungsnachweise und OSS-Anwendbarkeit müssen vor der Buchung geprüft sein. Die App prüft bei den EU-Vorlagen eine vorhandene UID, führt aber keine VIES-Gültigkeitsprüfung durch. Eine Zuordnung zur Gruppe „Geschäftskunden“ allein gewährt keine Steuerbefreiung.

Für EU-Standardfälle werden die Länderregeln für die anderen 26 EU-Mitgliedstaaten automatisch angelegt. Eigene Gruppen pro Land oder Steuersatz sind nicht erforderlich. Bei Verkäufen von Waren wird die Lieferadresse verwendet; fehlt sie bei einer EU-Warenlieferung, wird die Rechnungsadresse als Lieferziel geprüft. OSS erfordert ausdrücklich eine deutsche Lieferadresse. Einkaufsregeln und die normalen B2B-Dienstleistungsregeln verwenden die Rechnungsadresse. Bei einer ausländischen Rechnungsadresse kann österreichische Steuer weiterhin richtig sein; die frühere pauschale Sperre wurde entfernt.

Neue Gruppen werden ohne Preislisten-, Zahlungs-, Konten- oder Kreditlimitvorgaben angelegt. Bestehende Geschäftspartner werden beim Installieren oder Update nicht umgruppiert. Auch gleichnamige, vorher vorhandene eigene Gruppen werden nicht automatisch als Steuergruppen übernommen. Bereits bestätigte native Parteienregeln bleiben erhalten. Die niedrig priorisierten Gruppenregeln ergänzen diese; bei eigenen Regeln ist die native Reihenfolge aus Anzahl passender Bedingungen und danach der höheren Prioritätszahl zu berücksichtigen. Siehe [ERPNext Customer Group](https://docs.frappe.io/erpnext/customer-group), [Supplier Group](https://docs.frappe.io/erpnext/supplier-group) und [Tax Rule](https://docs.frappe.io/erpnext/tax-rule).

Bei einem neuen Beleg Kunde oder Lieferant auswählen und die Vorschlagsvorlage kontrollieren. Nach einer Änderung der Gruppe im Stamm den Geschäftspartner im offenen Beleg neu auswählen, damit ERPNext die Standardwerte erneut lädt. Bereits gespeicherte oder gebuchte Belege werden durch eine Gruppenänderung nicht umgestellt. Ein kleiner Adapter ergänzt bei den nativen Formularaufrufen fehlende Gruppen- und Adressfilter und übergibt die vollständigen Bedingungen an die unveränderte ERPNext-Regelsuche. Dadurch funktionieren auch Lieferantenangebot und Wareneingang ohne zusätzliche Belegfelder. Fehlende Gruppen und ungeeignete EU-/OSS-Adressen werden zusätzlich vor dem Buchen abgefangen. Für Interessentenangebote ohne bestätigten Kunden werden keine EU-/OSS-Standardfälle freigegeben.

### OSS und Sonderfälle

Die Company-Freigabe für Deutschland bleibt standardmäßig ausgeschaltet und wird beim Update nicht aktiviert. Nach bestätigter OSS-Behandlung schaltet das Speichern der Company die native Regel für die Gruppe „Privatkunden – Warenversand“ frei. Beim Ausschalten entfernt die App nur ihre eigene unveränderte OSS-Regel. Eigene oder nachträglich geänderte Regeln bleiben erhalten; eine deaktivierte Company-Freigabe verhindert trotzdem die Buchung mit der mitgelieferten deutschen OSS-Vorlage.

Für weitere OSS-Zielländer werden passende native Landesvorlagen und fachlich zugeordnete Artikelsteuersätze benötigt. Die mitgelieferte Auslandssatz-Matrix deckt Deutschland ab; sie behauptet keine vollständige EU-OSS-Abdeckung. Ein österreichischer ermäßigter Satz bestimmt keinen ausländischen ermäßigten Satz. OSS ist firmen- und umsatzabhängig; allgemeine B2C-Dienstleistungen werden deshalb nicht automatisch aus einer Privatkundengruppe auf OSS umgestellt.

Bei wechselnden Waren-/Dienstleistungsfällen, deutscher lokaler Umsatzsteuer im Einkauf, Reverse Charge, Drittlandexport/-einfuhr oder besonderen Befreiungen wird die passende native Steuervorlage am Beleg gewählt. Eigene native Vorlagen und explizite Steuerzeilen bleiben möglich. Für Drittlands-, Misch- und Befreiungsfälle ohne passende mitgelieferte Vorlage muss die erforderliche native Vorlage einschließlich Konten fachlich eingerichtet werden. Die Gruppenautomatik stellt solche Fälle nicht allein anhand des Landes steuerfrei.

Die umsatzsteuerliche Behandlung von Dienstleistungen richtet sich nach dem Leistungsort und den jeweiligen Ausnahmen ([USP: grenzüberschreitende Dienstleistungen](https://www.usp.gv.at/themen/steuern-finanzen/umsatzsteuer-ueberblick/weitere-informationen-zur-umsatzsteuer/umsaetze-mit-auslandsbezug/grenzueberschreitende-dienstleistungen.html)). Für innergemeinschaftliche Fernverkäufe gilt grundsätzlich das Bestimmungslandprinzip; die 10.000-Euro-Vereinfachung hat eigene Voraussetzungen und kann abgewählt werden ([USP: innergemeinschaftlicher Versandhandel](https://www.usp.gv.at/themen/steuern-finanzen/umsatzsteuer-ueberblick/weitere-informationen-zur-umsatzsteuer/umsaetze-mit-auslandsbezug/innergemeinschaftlicher-versandhandel.html)). Die Berechnung der Steuer und die OSS-Meldung sind getrennte Aufgaben ([USP: EU-OSS](https://www.usp.gv.at/themen/steuern-finanzen/umsatzsteuer-ueberblick/weitere-informationen-zur-umsatzsteuer/umsaetze-mit-auslandsbezug/Umsatzsteuer-One-Stop-Shop/EU-OSS.html)).

### Bestehende Konfiguration und BMD-Zuordnungen

Bestehende kategoriefreie native Steuerregeln für Kunden, Lieferanten und Länder bleiben erhalten; die App erzeugt dafür keine neuen Regeln aus zusätzlichen Parteifeldern. Eigene Vorlagen und abweichend konfigurierte gleichnamige Vorlagen werden nicht überschrieben. Weil Artikel und Parteien gemeinsam genutzt werden, beginnt ihre automatische Umstellung erst, wenn alle österreichischen Companies die erforderlichen Konten und Vorlagen besitzen. Fehlende oder abweichende Konfigurationen werden im Einrichtungsprotokoll festgehalten.

Bei der erstmaligen Umstellung einer Company werden erkennbare alte Steuergruppen und Artikelvorgaben auf die neutrale Gruppe und gemeinsame Ausnahmeprofile umgestellt, soweit die bisherige Konfiguration eindeutig ist. Diese Stammdatenmigration wird je Company einmal ausgeführt; spätere Updates ergänzen Vorlagen und Regeln, ohne bestehende Artikelsteuerzeilen erneut zu bereinigen. Individuelle oder uneindeutige Einstellungen bleiben erhalten. Gebuchte Belege, Steuerdetails und Export-Snapshots werden nicht umgeschrieben. Historisch verknüpfte Altvorlagen bleiben für die bisherigen Belege verfügbar. Für verknüpfte Rückgaben und bereits eingereichte Belege greifen die neuen Auswahlprüfungen nicht.

Für neue EU-Ausgangsbelege unterscheiden die ERPNext-Steuerkonten `3512` für Waren und `3513` für Dienstleistungen die beiden Nullsteuerfälle. Diese Konten werden im `BMD Tax Mapping` über `ERPNext Tax Account` zugeordnet; eine Steuerkategorie ist dafür nicht nötig. Bestehende Mappings für historische Konten und Kategorien bleiben für den Export alter Belege relevant. Der BMD-Export verwendet weiterhin die gespeicherten tatsächlichen Artikelsteuerdetails.

### Steuerdarstellung in den KMU-Druckvorlagen

Angebot, Auftrag, Ausgangsrechnung, Bestellung und Dropshipping verweisen auf ein gemeinsames **Print Format Field Template** namens **KMU Steuerübersicht**. Der normale Druckvorlagen-Builder enthält dafür nur einen kurzen Custom-HTML-Verweis. Das zentrale HTML/Jinja liegt gebündelt in `templates/print_formats/kmu_tax_summary.html` und wird bei der Installation als bearbeitbarer Feldvorlagen-Datensatz angelegt. Im ERPNext-Editor lässt sich die gemeinsame Steuerdarstellung damit an einer Stelle für alle fünf Vorlagen ändern. Lieferschein und Pickliste bleiben ohne Preise und Steuersummen.

Die Übersicht zeigt die tatsächlich verwendeten Steuersätze kompakt unter dem Nettobetrag. Sie verwendet ausschließlich gespeicherte Belegdetails und Steuerbeträge, keine aktuellen Artikel-Steuervorlagen. Rabatte, Fremdwährungen, Gutschriften, Vorzeichen für abziehbare Einkaufsabgaben und die konfigurierte Währungspräzision werden berücksichtigt. Die gerundeten Gruppenbeträge werden je Steuerzeile auf deren gespeicherten Betrag abgestimmt; 0-%-Gruppen erhalten keinen Rundungscent. Feste und mengenbezogene Zuschläge erscheinen ohne irreführendes Prozentzeichen. Reine Bewertungssteuern werden ausgelassen. Die separate Bargeld-/Endbetragsrundung des Belegs verändert die Steuerbeträge nicht.

Die App erstellt die zentrale Vorlage und die Verweise bei Neuinstallationen. Updates ersetzen erkennbare alte App-Steuertabellen, unveränderte frühere HTML-Steuerblöcke sowie die zuletzt mitgelieferte Kombination aus Artikel-Steueraufschlüsselung und gemeinsamer Steuersumme. Andere Layoutanpassungen bleiben erhalten. Eigene HTML-Änderungen an der zentralen Vorlage und eigene Steuerkomponenten werden bei späteren Updates nicht zurückgesetzt; nur nachweislich unveränderte frühere App-Versionen werden aktualisiert. Die Python-Druckvorbereitung berechnet keine Steuern.

## Ersteinrichtung je Company

1. Einen Datensatz `BMD Export Settings` für die Company anlegen und das Standardprofil oder eine Kopie davon auswählen.
2. Den BMD-Kontenplan in `BMD Account` über „Import XLSX/CSV“ zuerst als Vorschau prüfen und danach importieren. Bereits vorhandene Konten werden nicht überschrieben.
3. Eindeutige `BMD Account Mapping` und `BMD Party Mapping` anlegen.
4. Je Richtung, Steuersatz und Steuerfall ein `BMD Tax Mapping` anlegen. Für normale Umsatz-/Vorsteuer ist die Steuer im Bruttobetrag enthalten. Für ig. Erwerb, Reverse Charge und Bausteuer wird die ausgabeseitige Komponente exportiert und nicht zum offenen Rechnungsbetrag addiert.
5. Verwendete Cost Center, Projects und Accounting Dimensions über `BMD Dimension Mapping` abbilden.
6. Den Report `BMD Missing Mappings` für den ersten Exportzeitraum ausführen.

Fehlende oder gleichrangig mehrdeutige Mappings blockieren die Vorschau. Eine gleiche Kontonummer in ERPNext und BMD wird nie automatisch als Mapping interpretiert.

## Globale Jinja-Dateinamen

`document_filename_template` in den Company-Einstellungen wird bei jedem neuen Export auf jeden direkt verknüpften Anhang und auf ein optional erzeugtes Sales-Invoice-PDF angewandt. Das Template liefert nur den Stamm; die geprüfte Originalerweiterung wird automatisch angehängt.

Beispiel:

```jinja
{{ invoice_number }}-{{ party_name }}
```

Damit wird die Exportkopie von `test.pdf` beispielsweise zu `AR-2026-0042-Musterkunde.pdf`. Der originale ERPNext-`File`-Datensatz wird weder umbenannt noch verschoben. Der endgültige kollisionsfreie Name steht identisch in der CSV-Spalte `dokument` und im ZIP.

Freigegebene Variablen:

- `company`
- `voucher_type`, `voucher_type_code`, `voucher_name`
- `invoice_number`, `external_invoice_number`, `bill_no`
- `posting_date_yyyymmdd`
- `party`, `party_name`
- `return_against`
- `attachment_no`
- `original_stem`, `extension`

Das Jinja läuft in einer Sandbox mit `StrictUndefined`. Dokumentobjekte, Datenbankzugriffe, `frappe`, Attribute und aufrufbare Funktionen stehen nicht zur Verfügung. Pfade, Steuerzeichen und Windows-/ZIP-gefährliche Zeichen werden entfernt. Unbekannte Variablen, leere Resultate, nicht darstellbare Zeichen im gewählten CSV-Encoding und Namen über der BMD-Grenze blockieren die Vorschau. Über den Button „Test Attachment Filename“ kann das Template mit `test.pdf` geprüft werden.

## Exportablauf

1. Im Workspace `BMD Export` den `BMD Export Assistant` öffnen.
2. Company, Zeitraum und Belegarten wählen und die Vorschau erstellen.
3. Batch Items, Summen, Dokumentnamen, Fehler und Warnungen kontrollieren.
4. Einen Batch im Status `Ready` über „Generate Export“ starten.
5. Nach Status `Completed` CSV oder Transport-ZIP über die privaten Attach-Felder herunterladen.

Der Job prüft unmittelbar vor der Erzeugung alle Voucher-, Settings-, Profil-, Mapping- und Dokumentfingerprints erneut. Geänderte Daten verlangen eine neue Vorschau. Ein Redis-Lock verhindert Doppelstarts. Abgeschlossene Batches, Snapshots, Hashes und Batch Items sind unveränderlich. Ein Manager-Re-Export erzeugt eine getrennte Revision mit exakt den Vouchern der ersetzten Revision; der alte Batch wird erst nach erfolgreicher Erzeugung als `Superseded` markiert.

Der tägliche Aufbewahrungsjob entfernt nach den je Company konfigurierten `retention_days` ausschließlich die privaten CSV-/ZIP-Artefakte. Hashes, Snapshots, Batch Items und ein Löschprotokoll bleiben erhalten.

Wichtig für BMD NTCS: Das ZIP ist nur ein Transportpaket. ZIP entpacken und beim Buchungsimport ausschließlich `buchungen.csv` auswählen. Die Dokumente müssen beim Import im gleichen entpackten Ordner liegen.

## Fehlercodes

- `MISSING_MAPPING`: kein gültiges Mapping zum Belegdatum
- `AMBIGUOUS_MAPPING`: mehrere gleichrangige Treffer
- `AMBIGUOUS_TAX_COMPONENT`: nicht genau eine Steuerkomponente ist als BMD-Komponente markiert
- `ATTACHMENT_REQUIRED`, `ATTACHMENT_EMPTY`, `ATTACHMENT_TOO_LARGE`
- `ATTACHMENT_EXTENSION_NOT_ALLOWED`, `ATTACHMENT_MIME_NOT_ALLOWED`, `ATTACHMENT_MIME_MISMATCH`
- `ATTACHMENT_UNREADABLE`, `PDF_GENERATION_FAILED`
- `NET_RECONCILIATION_FAILED`, `GROSS_RECONCILIATION_FAILED`, `GL_RECONCILIATION_FAILED`
- `KORE_RECONCILIATION_FAILED`, `FOREIGN_GROSS_RECONCILIATION_FAILED`
- `FIELD_TOO_LONG`, `ENCODING_ERROR`, `ROW_LIMIT_EXCEEDED`

## Technische Verifikation

```sh
bench --site <site> migrate
bench --site <site> run-tests --app kmu_erp_austria \
  --module kmu_erp_austria.bmd_export.tests.test_transform
bench build --app kmu_erp_austria
```

Vor Produktivbetrieb bleibt ein manueller Import aller Fälle der Testmatrix aus dem Umsetzungsplan in einer BMD-NTCS-Testbuchhaltung erforderlich. Steuercodes, Konten, Filialen und Personenkonten sind mandantenspezifisch und werden bewusst nicht mit Beispieldaten vorbelegt.

Quelle: <https://www.bmd.at/Portaldata/1/Resources/help/00.00/OES/Documents/1109441501000002470.html>
