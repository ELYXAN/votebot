# Sheet umstellen: Daten, Übersicht und Hall of Fame in einer Mappe

Ziel: Tally schreibt nur in ein schlichtes Daten-Blatt. Das hübsche Blatt
zeigt diese Daten an und sortiert sich automatisch mit. Gespielte Spiele
landen in der Hall of Fame. Alles liegt in **einer** Mappe, ohne
`IMPORTRANGE` (keine Verzögerung mehr) und ohne `VLOOKUP` auf eine zweite
Datenquelle.

| Blatt | Inhalt | Wer schreibt |
|---|---|---|
| **Daten** (muss das **erste** Blatt sein) | reine Werte: Votes, Game, Plattform, Dauer, Folgeprojekte, Cover, Schwierigkeitsgrad, Guide | Tally (Votes, Sortierung, neue Spiele) und Streamer (Zusatzangaben) |
| **Leaderboard** / Übersicht | nur Formeln, liest „Daten“ zeilenweise | niemand, berechnet sich selbst |
| **Hall of Fame** | gespielte Spiele | Tally beim „Spiel gespielt“, Streamer für Platin am, 100% am, Playlist |

Voraussetzung: Tally **4.4.0** oder neuer. Ältere Versionen erwarten das
Daten-Blatt und kennen die Hall of Fame nicht.

> Vorher eine Kopie der Mappe anlegen (Datei → Kopie erstellen).

## 1. Blatt „Daten“ anlegen

1. Neues Blatt anlegen, „Daten“ nennen und ganz nach links ziehen.
2. In Zeile 1 diese Überschriften eintragen (A bis H):
   `Votes | Game | Plattform | Dauer | Folgeprojekte | Cover | Schwierigkeitsgrad | Guide`
3. Im „Leaderboard“ den Bereich **O3:V** (alle Spiele) markieren, kopieren und
   in „Daten“ bei **A2** über *Bearbeiten → Inhalte einfügen → Nur Werte*
   einfügen. Die Daten liegen dann als Werte vor, nicht als Formeln.

## 2. „Leaderboard“ auf „Daten“ umstellen

1. Zelle **O2**: die `IMPORTRANGE`-Formel ersetzen durch
   `=ARRAYFORMULA(Daten!A1:H)`
2. **S2:V2** (Überschriften) und **S3:V** (die `VLOOKUP`-Formeln) leeren.
   Sonst steht der Spiegelung aus O2 etwas im Weg (Fehler `#REF!`).
3. Spalte **W** („Short Game“) bleibt, wie sie ist.
4. Formeln in **A:H** und **W** so weit nach unten kopieren, wie es Spiele
   geben kann, z. B. bis Zeile 160 (Zeile auswählen, Ecke nach unten ziehen).
   Ebenso die Bereiche der bedingten Formatierung für F und G bis dahin
   erweitern.
5. Bedingte Formatierung für Difficulty prüfen: Die rote Regel muss
   `=$U3>=9` lauten. Im aktuellen Sheet prüft sie doppelt 7–8, deshalb
   bleiben 9/10 farblos.
6. Optional: Spalten O bis W ausblenden.
7. Optional, für leere Zeilen ohne `#N/A`:
   - A3: `=IF(LEN($C3)=0;"";IF(ROW()-2=1;"🥇 1";IF(ROW()-2=2;"🥈 2";IF(ROW()-2=3;"🥉 3";ROW()-2))))`
   - F3: `=IF(LEN($C3)=0;"";IFERROR(HYPERLINK(INDEX($V:$V;ROW());"⏱️ "&REGEXEXTRACT(INDEX($R:$R;ROW());"\d+")&"h");INDEX($R:$R;ROW())))`
   - G3: `=IF(LEN($C3)=0;"";IF(LEN(INDEX($U:$U;ROW()))=0;"";HYPERLINK(INDEX($V:$V;ROW());"💀 "&INDEX($U:$U;ROW())&"/10")))`

   Danach jeweils nach unten kopieren.

Die Farben für Dauer und Difficulty kommen aus der bedingten Formatierung
(nach Wert in R bzw. U). Feste Zellfarben in F und G würden beim Sortieren an
der falschen Zeile bleiben und können entfernt werden.

## 3. Hall of Fame

Bleibt, wie sie ist. Tally findet das Blatt am Namen „Hall of Fame“ und die
Spalten an ihren Überschriften (Emojis sind egal). Beim „Spiel gespielt“
trägt es in die nächste freie Zeile ein: Nummer, Cover (als Bild), Spiel,
Plattform, Votes, Start am (heute), Dauer, Difficulty.

## 4. Tally verbinden

1. Die Mappe mit der E-Mail-Adresse des Tally-Service-Accounts als
   **Bearbeiter** teilen. Die Adresse steht in Tally unter
   *Einrichtung → Google Sheet*.
2. In Tally unter *Einrichtung → Google Sheet* den Link der Mappe eintragen
   und „Verbindung testen“.
3. Einen Test-Vote abgeben (Dashboard → Manueller Vote) und prüfen, dass das
   Leaderboard sofort mitsortiert.
4. Die alte Mappe „Bot Playlist“ und das Blatt „Datenquelle“ werden danach
   nicht mehr gebraucht. Erst löschen, wenn alles läuft.

Beim ersten Öffnen einer kopierten Mappe zeigen Bilder `#REF!`. Dann einmal
oben auf **„Zugriff erlauben“** klicken.

## Was Tally nie anfasst

Tally liest und schreibt nur das erste Blatt („Daten“) und die Hall of Fame.
Formeln, Bilder und Formatierung im Leaderboard bleiben unberührt. Vor jedem
ersten Schreiben eines Tages und vor riskanten Aktionen legt Tally eine
Sicherung an (Dashboard → Einstellungen → Sheet-Sicherung).
