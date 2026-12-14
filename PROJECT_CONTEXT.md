# Sector Alarm – Home Assistant Read-only Integration

## Projektets mål

Vi ska skapa en privat fork av den befintliga Sector Alarm-integrationen för Home Assistant.

Utgångspunkt:
https://github.com/gjohansson-ST/sector

Målet är att kunna använda information från Sector Alarm i Home Assistant för att skapa automationer, utan att Home Assistant ska kunna styra larmet eller låsen.

## Hårdvara och miljö

- Home Assistant OS 2026.12.x.
- Home Assistant körs på en MacBook Pro 13" (2015).
- Installation via Home Assistant OS på intern SSD.
- Bluetooth-adapter: MacBookens inbyggda Broadcom Bluetooth.
- Home Assistant har 2FA aktiverat.
- Fjärråtkomst sker via Tailscale.
- Backuper sparas krypterat i Google Drive.

## Sector Alarm-installation

- Vanligt Sector Alarm-system med larmpanel och trådlösa sensorer.
- Två Yale Doorman med Sector Alarm-moduler.
- Upplåsning med kod på Yale Doorman avaktiverar larmet.
- Larmet kan aktiveras från dörrarna genom att hålla in låsknappen, ange kod och trycka på låsknappen igen.
- Sector erbjuder inte separata konton med begränsade API-behörigheter.

## Funktionalitet vi vill behålla

Vi vill kunna läsa information från Sector Alarm och använda den i Home Assistant:

- Larmstatus.
- Låsstatus.
- Dörr- och fönsterstatus.
- Temperatur.
- Luftfuktighet.
- Övriga tillgängliga sensorer.
- Händelser, exempelvis när någon låser upp en dörr.

## Absoluta säkerhetskrav

Detta är projektets viktigaste krav.

Home Assistant-integrationen ska vara read-only.

Den får aldrig kunna:

- Aktivera eller avaktivera larmet.
- Låsa eller låsa upp dörrar.
- Skicka andra styrkommandon till Sector Alarm.
- Exponera tjänster eller entiteter som möjliggör sådan styrning.

Det räcker inte att dölja knappar eller entiteter i användargränssnittet.

Vi vill ta bort den underliggande styrfunktionaliteten och alla skrivande API-anrop.

Credentials ska:
- Lagras lokalt i Home Assistant.
- Aldrig skrivas in i källkoden.
- Aldrig checkas in i Git.
- Aldrig loggas eller exponeras i diagnostik.

## Arbetsmetod

1. Börja med att analysera hela originalkodbasen.
2. Kartlägg autentisering och samtliga API-anrop.
3. Identifiera alla funktioner som kan ändra tillstånd hos Sector Alarm.
4. Identifiera vilka läsande funktioner som behövs för önskad funktionalitet.
5. Presentera en ändringsplan innan någon kod ändras.
6. Implementera read-only-funktionaliteten.
7. Skapa tester som verifierar att inga skrivande API-anrop kan göras.
8. Dokumentera kvarvarande säkerhetsrisker.

## Viktiga begränsningar

- Ändra inte koden innan analysen är klar.
- Anta inte att en funktion är read-only bara för att den heter sensor eller status.
- Granska även indirekta API-anrop och autentiseringsflöden.
- Bevara originalets fungerande läsfunktionalitet.
- Inga credentials eller personliga uppgifter får förekomma i tester eller commits.
- Alla ändringar ska kunna granskas och motiveras.

## Första uppgiften

Analysera repositoryt utan att ändra några filer.

Presentera:
1. Projektets arkitektur och filstruktur.
2. Hur autentisering mot Sector fungerar.
3. Samtliga API-endpoints och vilka HTTP-metoder som används.
4. Alla funktioner som kan påverka larm, lås eller andra enheter.
5. Alla läsfunktioner vi kan behålla.
6. En konkret plan för att skapa en verkligt read-only-integration.

Gör inga kodändringar förrän analysen och ändringsplanen har presenterats.