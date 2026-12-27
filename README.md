# Kwakkel 🦆

[![Docker](https://github.com/YellowDucky26/ducky-craft-bot/actions/workflows/docker.yml/badge.svg)](https://github.com/YellowDucky26/ducky-craft-bot/actions/workflows/docker.yml)
[![Release](https://img.shields.io/github/v/release/YellowDucky26/ducky-craft-bot)](https://github.com/YellowDucky26/ducky-craft-bot/releases)

**Kwakkel** is de Discord-bot van de **Ducky-Craft**-server (repo: `ducky-craft-bot`).
Hij koppelt Discord aan Jellyseerr en Jellyfin:

- **Media aanvragen** met `/request`: zoeken met autocomplete, een kaart met
  poster en status, en één klik op *Aanvragen*. Bij series kies je welke
  seizoenen. De aanvraag komt in Jellyseerr op naam van de juiste gebruiker,
  met diens eigen rechten, quota en auto-approve. Inspiratie nodig? `/trending`
  en `/upcoming`.
- **Problemen melden** met `/issue` (beeld, geluid, ondertitels). De melder
  krijgt een DM zodra het is opgelost.
- **De bibliotheek**: `/now-playing` laat zien wie er wat kijkt, `/whats-new`
  wat er nieuw is. Elke week (of dag) plaatst de bot zelf een overzicht met
  posters van de nieuwe films en afleveringen.
- **Accountbeheer**: `/reset-password` stuurt een nieuw Jellyfin-wachtwoord per
  DM. Verlaat een gekoppeld lid de server, dan meldt de bot dat in het
  adminkanaal met knoppen om het Jellyfin-account uit te schakelen of te
  verwijderen. Op de 1e van de maand volgt een lijst met inactieve accounts,
  en `/stats` geeft cijfers over bibliotheek, accounts en aanvragen.
- **Uitnodigen** met `/invite discord` (een invitelink) of `/invite jellyfin`
  (maakt een Jellyfin-account, importeert het in Jellyseerr, koppelt het aan
  het Discord-lid en stuurt de inloggegevens per DM).
- **Notificaties**:
  - Meldingen van Jellyseerr via een webhook. Een nieuwe aanvraag komt in het
    adminkanaal met de knoppen **Goedkeuren** en **Afwijzen**. *Goedgekeurd* en
    *Nu beschikbaar* komen in het aanvraagkanaal en gaan ook per DM naar de
    aanvrager, met een knop *Kijk in Jellyfin*.
  - `/announce` voor aankondigingen, met een optionele rol- of @everyone-ping.
  - `/embed` om een opgemaakt bericht (velden, kleuren, footer) uit een
    JSON-bestand te plaatsen of later bij te werken, bv. de serverregels.
  - `POST /notify` zodat andere diensten (Minecraft-server, scripts, ...) via
    de bot een bericht kunnen sturen.
- **Status**: de bot laat zien hoeveel leden er online zijn (*Kijkt naar 12
  online leden*), elke 5 minuten bijgewerkt.
- **Doorsturen**: stuurt iemand de bot een DM of pingt iemand de bot in een
  kanaal, dan krijgt `FORWARD_USER_ID` dat bericht als DM, met bijlagen en
  een knop naar het originele bericht.
- **Moderatie**: `/warn`, `/timeout`, `/kick`, `/ban`, `/purge` en
  `/slowmode`, met genummerde cases, een modlog en automatisch een time-out
  na een aantal waarschuwingen.
- **Chatten met een lokale AI** (optioneel): koppel Ollama, LM Studio,
  llama.cpp of vLLM en leden kunnen met Kwakkel praten via DM, een ping, een
  reply, `/ask` of in vaste chatkanalen.
- **Beheerpagina** op `/admin`: wat er draait, welke accounts gekoppeld zijn,
  de moderatie-cases en live al het verkeer dat de bot in- en uitgaat.

Zusterproject van
[proxmox-discord-relay](https://github.com/YellowDucky26/proxmox-discord-relay) en
[truenas-discord-relay](https://github.com/YellowDucky26/truenas-discord-relay).

## Commando's

| Commando | Wie | Wat |
|---|---|---|
| `/request title:` | iedereen | Film of serie zoeken en aanvragen. Bij series kies je de seizoenen; standaard alle ontbrekende. |
| `/trending [type]` | iedereen | Populaire films en series van deze week, met een keuzelijst om meteen aan te vragen. |
| `/upcoming [type]` | iedereen | Films of series die binnenkort uitkomen. |
| `/issue title: type: description: [season] [episode]` | iedereen | Probleem melden bij een titel die in Jellyfin staat. |
| `/my-requests` | iedereen | Je laatste 10 aanvragen met status, en hoeveel je nog mag aanvragen. |
| `/now-playing` | iedereen | Wie kijkt er nu wat op Jellyfin? |
| `/whats-new [days]` | iedereen | Wat er de afgelopen dagen (standaard 7) aan Jellyfin is toegevoegd. |
| `/reset-password [member]` | iedereen | Nieuw tijdelijk Jellyfin-wachtwoord per DM. Admins kunnen een `member` opgeven. Werkt niet voor Jellyfin-beheerders. |
| `/my-account` | iedereen | Aan welk Jellyseerr-account ben je gekoppeld? Met een knop om je e-mailadres in te vullen of te wijzigen. |
| `/invite discord [max_uses] [expires]` | invite-rol / admin | Invitelink, standaard 1× te gebruiken en 1 dag geldig. |
| `/invite jellyfin member: [username]` | admin | Jellyfin-account voor een lid. |
| `/link member: user:` | admin | Discord-lid handmatig aan een Jellyseerr-account koppelen. Het lid krijgt een DM om zelf een e-mailadres in te vullen. |
| `/unlink member:` | admin | Koppeling verwijderen. |
| `/announce [channel] [ping]` | admin | Aankondiging versturen; titel en tekst vul je in een venster in. |
| `/embed file: [channel] [ping] [edit]` | admin | Bericht met embeds uit een JSON-bestand plaatsen, of met `edit` (berichtlink) een eerder bericht van de bot bijwerken. |
| `/stats` | admin | Bibliotheek, accounts, aanvragen deze maand, wie het meest aanvraagt en kijkt. |
| `/inactive` | admin | Jellyfin-accounts die al `INACTIVE_DAYS` dagen niets hebben gekeken. |
| `/ask question:` | iedereen | Vraag iets aan de lokale AI (als die is ingesteld). |
| `/chat-reset` | iedereen | Laat Kwakkel het gesprek in dit kanaal vergeten. |
| `/report-outage service: description:` | melders (`AGENT_ROLE_IDS`) / admin | Storing melden bij de homelab-agent, die kijkt of er echt iets mis is (als die is ingesteld). |
| `/prompt prompt: [new]` | `PROMPT_USER_IDS` | Een prompt naar Claude sturen; alleen jij ziet het antwoord (als dat is ingesteld). |
| `/prompt-reset` | `PROMPT_USER_IDS` | Een nieuw gesprek met Claude beginnen. |
| `/warn member: reason:` | moderator | Waarschuwing met DM aan het lid. Na `WARN_TIMEOUT_AFTER` waarschuwingen volgt automatisch een time-out. |
| `/warnings member:` | moderator | Alle cases van een lid. |
| `/unwarn case:` | moderator | Een waarschuwing intrekken. |
| `/timeout member: duration: [reason]` | moderator | Time-out, bv. `10m`, `2u`, `1d` (hooguit 28 dagen). |
| `/untimeout member:` | moderator | Time-out opheffen. |
| `/kick member: [reason]` | moderator | Lid uit de server zetten; het lid krijgt eerst een DM met de reden. |
| `/ban user: [reason] [delete_days]` | moderator | Bannen, ook op gebruikers-ID; eventueel met de berichten van de laatste dagen. |
| `/unban user_id: [reason]` | moderator | Ban opheffen. |
| `/purge amount: [member]` | moderator | De laatste 1-100 berichten in dit kanaal verwijderen, eventueel alleen van één lid. |
| `/slowmode seconds:` | moderator | Slowmode in dit kanaal (0 = uit). |

**Admin** is iedereen met het recht *Server beheren* of een rol uit
`ADMIN_ROLE_IDS`. **Moderator** is een admin, iemand met een rol uit
`MOD_ROLE_IDS`, of iemand met het bijbehorende Discord-recht (*Leden
time-outen*, *Leden kicken*, *Leden bannen*, *Berichten beheren*, *Kanalen
beheren*). De moderatiecommando's zijn standaard alleen zichtbaar voor wie dat
Discord-recht heeft. `/link`, `/unlink`, `/announce`, `/embed`, `/stats` en `/inactive` zijn standaard alleen
zichtbaar voor *Server beheren*. Dat kun je per rol aanpassen onder
Serverinstellingen → Integraties → bot.

### Opgemaakte berichten met `/embed`

Voor vaste berichten zoals de serverregels of een welkomstbericht. Maak het
bericht in [Discohook](https://discohook.app) (of schrijf de JSON zelf) en
upload het bestand bij `/embed file:`. Het formaat is dat van een
Discord-webhook:

```json
{
  "content": null,
  "embeds": [
    {
      "title": "Serverregels",
      "description": "Deze regels gelden in Minecraft en op Discord.",
      "color": "#27ae60",
      "fields": [{ "name": "Algemeen", "value": "**1. Respect voor iedereen**" }],
      "footer": { "text": "Veel plezier!" }
    }
  ]
}
```

Een Discohook-export, één los embed-object of een lijst embeds werkt ook.
De bot controleert het bestand vóór het versturen: geldige JSON, de limieten
van Discord (10 embeds, 25 velden van 1024 tekens, 6000 tekens per bericht)
en kanaalvermeldingen zonder ID zoals `<#REGELS-ID>`. Vermeldingen in het
bestand pingen nooit; daarvoor is de optie `ping`.

Regels aangepast? Gebruik `edit:` met de link naar het bericht (rechtsklik →
*Link naar bericht kopiëren*), dan werkt de bot dat bericht bij in plaats van
een nieuw te plaatsen. Dat kan alleen bij berichten van de bot zelf.

### Berichten aan de bot doorsturen

Zet `FORWARD_USER_ID` op het gebruikers-ID van degene die berichten aan de
bot moet ontvangen (rechtsklik op jezelf → *Gebruikers-ID kopiëren*). De bot
stuurt die persoon dan een DM bij:

- elke DM aan de bot;
- elk bericht in de server waarin de bot gepingd wordt (`@Kwakkel`), ook als
  antwoord met ping.

Elke DM toont wie het stuurde (met ID), waar, de tekst en de bijlagen. Bijlagen
tot samen 10 MB gaan als bestand mee, grotere als link. Berichten van bots en
van de ontvanger zelf worden niet doorgestuurd. Antwoorden gaat niet via de
bot: klik op de naam bovenaan om de afzender zelf een bericht te sturen.

De privileged *Message Content Intent* is hiervoor niet nodig. Discord geeft
een bot altijd de tekst van DM's en van berichten waarin de bot zelf genoemd
wordt. Pingt iemand de **rol** van de bot in plaats van de bot, dan kan de
tekst leeg blijven; dat staat dan als *(geen tekst zichtbaar)* in de DM.

### Moderatie

Elke actie krijgt een casenummer en komt in het modlog (`MOD_LOG_CHANNEL_ID`,
standaard het adminkanaal) en op de beheerpagina. Het lid krijgt een DM met de
reden; bij een kick of ban vóórdat het lid de server uit gaat. De bot weigert
leden met een even hoge of hogere rol dan de moderator, de eigenaar en zichzelf.
De rol van de bot moet in de rollenlijst **boven** de leden staan die hij moet
kunnen modereren.

Met `WARN_TIMEOUT_AFTER=3` krijgt een lid bij de 3e, 6e, 9e ... waarschuwing
automatisch een time-out van `WARN_TIMEOUT_MINUTES` minuten. Met
`WARN_TIMEOUT_AFTER=0` staat dat uit.

Woordfilters en spamfilters zitten niet in de bot. Daarvoor is Discords eigen
*AutoMod* (Serverinstellingen → AutoMod) beter: die werkt ook als de bot offline is.

### Chatten met een lokale AI

Kwakkel kan praten via elke server met een OpenAI-compatibele API:

| Server | `AI_URL` |
|---|---|
| [Ollama](https://ollama.com) | `http://<host>:11434` |
| LM Studio | `http://<host>:1234/v1` |
| llama.cpp (`llama-server`) | `http://<host>:8080/v1` |
| vLLM, LocalAI | `http://<host>:8000/v1` |

Zet `AI_MODEL` op de naam van het model (bij Ollama bv. `llama3.1:8b` of
`qwen3:14b`; `ollama list` toont ze). Een URL zonder pad krijgt vanzelf `/v1`
erachter. Op de beheerpagina zie je of de AI bereikbaar is en of het model bestaat.

De bot antwoordt op:

- DM's (uit te zetten met `AI_DM=false`);
- berichten waarin de bot gepingd wordt, en replies op berichten van de bot;
- `/ask`;
- elk bericht in de kanalen uit `AI_CHANNEL_IDS` (en hun draadjes). Daarvoor
  moet de **Message Content Intent** aan staan in het Developer Portal
  (*Bot → Privileged Gateway Intents*); zonder `AI_CHANNEL_IDS` is die niet nodig.

De bot onthoudt per kanaal de laatste `AI_HISTORY` berichten, tot een herstart
of `/chat-reset`. Hij noemt de spreker bij naam, zodat de AI groepsgesprekken
kan volgen. Per lid zijn er `AI_RATE_LIMIT` berichten per minuut toegestaan;
daarboven reageert de bot met ⏳. Met `AI_ROLE_IDS` mag alleen wie een van die
rollen heeft chatten. Antwoorden van de AI pingen nooit iemand, ook geen
`@everyone`. De persoonlijkheid stel je in met `AI_SYSTEM_PROMPT`. Denkstappen
van redeneermodellen (`<think>...</think>`) worden weggelaten.

Staat zowel de AI als `FORWARD_USER_ID` aan, dan worden berichten waarop de AI
antwoordt niet doorgestuurd. Die gesprekken zie je in het verkeer op de beheerpagina.

### Storingen melden met `/report-outage`

Leden kunnen melden dat iets niet werkt, bijvoorbeeld "Jellyfin laadt niet op
de tv". De bot stuurt de melding naar een homelab-agent: een n8n-workflow die
met Claude Code **alleen-lezend** op de servers kijkt (containers, logs,
configuratie, documentatie). Het lid krijgt binnen een paar minuten een kort
antwoord, alleen voor hem zichtbaar: is er iets mis, of ziet alles er aan de
kant van de server goed uit? Dat antwoord bevat geen interne details zoals
IP-adressen, hostnamen of logregels.

Het volledige verslag gaat naar de beheerder. Stelt de agent een oplossing
voor, dan staan de exacte commando's in dat verslag, en worden ze pas
uitgevoerd als de beheerder op *Ja, voer uit* klikt. Wat een lid typt, telt
voor de agent alleen als aanwijzing en nooit als opdracht.

| Variabele | Betekenis |
|---|---|
| `AGENT_URL` | Webhook van de agent, bv. `http://192.168.1.12:5678/webhook/storing`. Leeg = uit. |
| `AGENT_SECRET` | Gedeeld geheim, gaat mee als header `X-Agent-Secret`. Moet gelijk zijn aan `AGENT_SECRET` van n8n. |
| `AGENT_ROLE_IDS` | Rollen die mogen melden. Leeg = alleen admins. |
| `AGENT_RATE_LIMIT` | Meldingen per lid per uur (standaard 3, 0 = onbeperkt). |
| `AGENT_TIMEOUT` | Hoelang de bot op het antwoord wacht, 30-840 s (standaard 600). |

De agent pakt één zaak tegelijk; is hij bezig, dan vraagt de bot het lid het
over een paar minuten opnieuw te proberen.

### Prompts naar Claude

De gebruikers in `PROMPT_USER_IDS` kunnen Kwakkel een DM sturen of `/prompt`
gebruiken; Claude antwoordt, en kan daarbij op de servers kijken. DM en `/prompt` delen één gesprek per gebruiker, tot `/prompt-reset` of
een herstart van de bot. DM's van anderen werken zoals voorheen. De teksten
staan, net als andere DM's, in het verkeer op de beheerpagina.

| Variabele | Betekenis |
|---|---|
| `PROMPT_URL` | Chatdienst van de homelab-agent, bv. `http://192.168.1.12:8082/chat`. Leeg = uit. |
| `PROMPT_SECRET` | Gedeeld geheim, gaat mee als header `X-Agent-Secret`. |
| `PROMPT_USER_IDS` | Discord-gebruikers-ID's die prompts mogen sturen. |
| `PROMPT_TIMEOUT` | Hoelang de bot op het antwoord wacht, 30-840 s (standaard 600). |
| `PROMPT_EXEC_URL` | Uitvoerdienst, bv. `http://192.168.1.12:8083/run`. Leeg = Claude kan alleen lezen. |
| `PROMPT_EXEC_SECRET` | Eigen geheim van de uitvoerdienst. |

Met `PROMPT_EXEC_URL` kan Claude ook commando's laten uitvoeren. Een vast script
(geen AI) in de uitvoerdienst beslist: bekende veilige commando's lopen meteen
en worden gemeld, al het andere geldt als kritiek. Daarvoor stuurt de bot een
embed met de exacte commando's en de knoppen *Uitvoeren* en *Afwijzen*. Zonder
klik binnen 30 minuten, of na een herstart van de bot, gebeurt er niets.

### Commando's van de homelab-agent goedkeuren

Stelt de homelab-agent bij een storing iets voor wat niet automatisch mag, dan
plaatst Kwakkel dat verzoek met de exacte commando's en de knoppen *Uitvoeren*
en *Afwijzen*. Alleen gebruikers in `PROMPT_USER_IDS` kunnen klikken, ook zonder
VPN: de bot geeft de keuze intern door aan n8n. De status staat in hetzelfde
bericht. Een verzoek is 4 uur geldig en overleeft een herstart van de bot.

Dit staat aan zodra `AGENT_URL`, `AGENT_SECRET` en `PROMPT_USER_IDS` zijn
ingevuld en er een kanaal is: `AGENT_CHANNEL_ID`, of anders `UPDATES_CHANNEL_ID`.
n8n gebruikt `POST /agent/approval` en `POST /agent/result`, met `AGENT_SECRET`
in de header `X-Agent-Secret`. Reageert de bot niet, dan plaatst n8n zelf een
bericht met weblinks, die alleen op het LAN of via VPN werken.

### Container-updates goedkeuren

`homelab-update` stuurt elke zondag per host een overzicht naar de bot. Per
container staat er een regel met de status en de knoppen *Bijwerken* en
*Overslaan*, alleen voor de gebruikers in `PROMPT_USER_IDS`. De bot werkt het
bericht bij als de update start en als de uitslag binnenkomt: ⏳ wacht op
akkoord, 🔄 bezig, ✅ bijgewerkt, ↩️ teruggezet, ❌ mislukt, ⛔ overgeslagen of
⌛ verlopen. De knoppen werken ook na een herstart van de bot, tot het akkoord
verloopt (8 dagen) of er een nieuwer overzicht is.

| Variabele | Betekenis |
|---|---|
| `UPDATES_CHANNEL_ID` | Kanaal voor het overzicht. Leeg = uit. |
| `UPDATES_REPORT_SECRET` | Geheim waarmee de hosts insturen (`X-Agent-Secret`). |
| `UPDATES_EXEC_URL` | Uitvoerdienst, bv. `http://192.168.1.12:8083/update`. |
| `UPDATE_SECRET` | Controleert de handtekening van een akkoord. |

`PROMPT_EXEC_SECRET` en `PROMPT_USER_IDS` moeten ook ingevuld zijn. De bot
heeft in het kanaal *View Channel*, *Send Messages* en *Embed Links* nodig. Is
de bot niet bereikbaar, dan plaatst `homelab-update` het overzicht zelf via een
webhook, met weblinks in plaats van knoppen.

### Beheerpagina

Zet `ADMIN_PASSWORD` (minstens 12 tekens, bv. `openssl rand -base64 18`) en open
`http://<bot-host>:8688/admin`. Je ziet er:

- **Wat er draait**: Discord, Jellyseerr, Jellyfin, de lokale AI, de webhooks,
  moderatie, doorsturen en de geplande berichten, elk met een live controle.
  Klik op een onderdeel voor de details.
- **Verkeer**: alles wat de bot binnenkrijgt (slash-commando's, knoppen,
  formulieren, DM's, pings, webhooks) en alles wat hij verstuurt (berichten,
  DM's, antwoorden, aanroepen naar Jellyseerr, Jellyfin en de AI), live en
  doorzoekbaar. Waarschuwingen en fouten van de bot staan er ook tussen.
- **Gesprekken**, met twee lijsten:
  - **DM's**: de privégesprekken tussen leden en Kwakkel. Je leest ze live
    mee, ook de meldingen en AI-antwoorden die de bot zelf stuurde, en je
    antwoordt als Kwakkel: het lid krijgt gewoon een DM van de bot. Via de
    zoekbalk of de knop *Bericht sturen* bij Accounts begin je een nieuw
    gesprek met een lid.
  - **Kanalen**: elk kanaal en open draadje waar Kwakkel kan kijken, per
    categorie. Je leest de laatste berichten en schrijft als Kwakkel. Kanalen
    waar hij niet mag schrijven staan erbij als *alleen lezen*. Vermeldingen
    (`@iemand`, `@everyone`) pingen alleen als je *@vermeldingen laten pingen*
    aanvinkt.

  Bij beide kun je afbeeldingen en andere bestanden meesturen: met de
  `＋`-knop, door ze op het gesprek te slepen of door een afbeelding te plakken
  (Ctrl+V). Tot 10 bijlagen per bericht; samen hooguit 10 MB, in een geboostte
  server meer. Berichten die jij via de pagina stuurt, krijgen een gele rand.
- **Accounts**: welke Discord-leden aan welk Jellyseerr-account gekoppeld zijn,
  wie er vertrokken is, en welke Jellyseerr-accounts nog geen koppeling hebben.
- **Moderatie**: alle cases.

Om in kanalen ook de tekst van leden te lezen, heeft de bot de **Message
Content Intent** nodig: zet `MESSAGE_CONTENT_INTENT=true` in `bot.env` én de
intent aan in het Developer Portal (*Bot → Privileged Gateway Intents*), anders
start de bot niet. Zonder de intent zie je in kanalen alleen berichten van
Kwakkel en berichten waarin hij genoemd wordt; DM's zijn altijd leesbaar.

De berichten zelf haalt de pagina steeds uit Discord; in `conversations.json`
staat alleen met wie de bot gesprekken heeft. Gesprekken van vóór deze versie
verschijnen pas in de lijst als er een nieuw bericht bij komt. Een lid met DM's
dicht voor de server kan niets van Kwakkel ontvangen; dat meldt de pagina.

Het verkeer staat ook in `activity.jsonl` in de datamap (tot 5 MB, daarna
`activity.1.jsonl`). Let op: daarin staan ook de teksten van DM's en
chatberichten aan de bot. Tokens, API-sleutels en wachtwoorden worden niet
gelogd.

Na 5 mislukte inlogpogingen wordt een IP-adres 10 minuten geblokkeerd. Een
sessie blijft een week geldig; een nieuw `ADMIN_PASSWORD` logt iedereen uit.
De pagina draait op dezelfde poort als de webhooks. Zet hem niet open naar
internet. Wil je er van buitenaf bij, gebruik dan een VPN (WireGuard,
Tailscale) of een reverse proxy met HTTPS en extra authenticatie.

### Hoe weet de bot wie wie is?

Een aanvraag moet in Jellyseerr op de juiste naam komen. De bot zoekt de
Jellyseerr-gebruiker bij een Discord-lid op deze manieren, in deze volgorde:

1. Een eerder opgeslagen koppeling (`data/links.json`).
2. Het Discord-ID in het Jellyseerr-profiel (*Profiel → Instellingen →
   Notificaties → Discord*). Leden kunnen dit zelf invullen.
3. Wie via `/invite jellyfin` binnenkomt, wordt automatisch gekoppeld.
4. Een admin koppelt met `/link`. Dat zet het Discord-ID ook meteen in het
   Jellyseerr-profiel.

Zonder koppeling legt de bot uit hoe je die maakt. Er wordt dan niets op
naam van de admin aangevraagd.

## Installatie

### 1. Discord-applicatie

1. Ga naar <https://discord.com/developers/applications> → **New Application**.
2. Kies **Bot** → **Reset Token** en kopieer het token (`DISCORD_TOKEN`).
   Zet op dezelfde pagina onder *Privileged Gateway Intents* de
   **Server Members Intent** aan. Zonder die intent start de bot niet.
   Gebruik je AI-chatkanalen (`AI_CHANNEL_IDS`) of `MESSAGE_CONTENT_INTENT=true`,
   zet dan ook de **Message Content Intent** aan.
3. Kies **OAuth2 → URL Generator**: scopes `bot` en `applications.commands`,
   met deze rechten: *View Channels*, *Send Messages*, *Embed Links*,
   *Create Instant Invite*, en *Manage Roles* als je `MEMBER_ROLE_ID` gebruikt.
   Voor moderatie: *Moderate Members*, *Kick Members*, *Ban Members*,
   *Manage Messages*, *Manage Channels*, *Read Message History* en *Add Reactions*.
   Om via de beheerpagina bijlagen te sturen: *Attach Files*.
   Geef ook *View Audit Log* als je bij een vertrek wilt zien of iemand
   gekickt of verbannen is.
   Je kunt ook deze link gebruiken, met je eigen client-ID (alle rechten
   hierboven behalve *View Audit Log*):
   `https://discord.com/oauth2/authorize?client_id=JOUW_ID&scope=bot+applications.commands&permissions=1099780189271`

   Draait de bot al? Dan hoef je hem niet opnieuw uit te nodigen: geef de rol
   van de bot de extra rechten in de serverinstellingen.
4. Zet in Discord de ontwikkelaarsmodus aan (Instellingen → Geavanceerd). Daarna
   kun je met rechtsklik → *ID kopiëren* de server-, kanaal- en rol-ID's
   ophalen.

Staat `MEMBER_ROLE_ID` aan, sleep dan de rol van de bot **boven** die rol in de
rollenlijst. Anders mag de bot de rol niet toekennen.

### 2. API-sleutels

- **Jellyseerr**: Instellingen → Algemeen → *API Key* (`JELLYSEERR_API_KEY`).
- **Jellyfin** (voor `/invite jellyfin`, `/now-playing`, `/whats-new`,
  `/reset-password`, het overzicht van nieuwe titels en accountbeheer):
  Dashboard → API-sleutels → `+` (`JELLYFIN_API_KEY`).

### 3. Bot starten

Kopieer `bot.env.example` en vul de waarden in. Verplicht zijn `DISCORD_TOKEN`,
`GUILD_ID`, `JELLYSEERR_URL`, `JELLYSEERR_API_KEY` en `WEBHOOK_SECRET` (een
lange willekeurige string, bv. `openssl rand -hex 24`).

De bot is er als kant-en-klare image: `ghcr.io/yellowducky26/ducky-craft-bot`
(amd64 en arm64).

| Tag | Wat |
|---|---|
| `latest` | de laatste release (aanrader) |
| `1`, `1.2`, `1.2.3` | vastzetten op een (hoofd)versie |
| `main` | elke push naar `main`: nieuwste, maar nog niet uitgebracht |
| `beta` | de ontwikkelversie van de branch `beta`, om nieuwe functies te testen; kan stuk zijn |

#### Met Docker Compose (aanrader)

Zet `compose.yaml` en je ingevulde `bot.env` in dezelfde map en start:

```bash
docker compose up -d
```

Updaten naar de nieuwste release:

```bash
docker compose pull && docker compose up -d
```

De data (`links.json`) staat in het volume `ducky-bot-data` en blijft bij een
update bewaard.

Liever een map op de host, zoals `./ducky-bot-data:/data`? De bot draait als
`nobody` (uid 65534) en moet in die map kunnen schrijven. Maakt Docker de map
zelf aan, dan is `root` de eigenaar en stopt de bot bij het starten met
*Kan niet schrijven in de datamap*. Geef de map dan eenmalig de juiste eigenaar:

```bash
mkdir -p ducky-bot-data && sudo chown 65534:65534 ducky-bot-data
```

#### Met `docker run`

```bash
docker run -d --name ducky-craft-bot --restart unless-stopped \
  --env-file bot.env -e DATA_DIR=/data -v ducky-bot-data:/data -p 8688:8688 \
  ghcr.io/yellowducky26/ducky-craft-bot:latest
```

Of zelf bouwen: `docker build -t ducky-craft-bot .`

#### Zonder Docker (systemd)

```bash
sudo useradd --system --no-create-home ducky-bot
sudo git clone https://github.com/YellowDucky26/ducky-craft-bot /opt/ducky-craft-bot
sudo python3 -m venv /opt/ducky-craft-bot/.venv
sudo /opt/ducky-craft-bot/.venv/bin/pip install -r /opt/ducky-craft-bot/requirements.txt
sudo install -d -m 700 /etc/ducky-craft-bot
sudo install -m 600 bot.env.example /etc/ducky-craft-bot/bot.env   # en invullen
sudo cp /opt/ducky-craft-bot/ducky-craft-bot.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now ducky-craft-bot
```

De standaardpoort is **8688**. Zo kan de bot naast de Proxmox-relay (8686) en
de TrueNAS-relay (8687) op dezelfde host draaien.

### 4. Jellyseerr-webhook

Instellingen → Notificaties → **Webhook**:

| Veld | Waarde |
|---|---|
| Webhook-URL | `http://<bot-host>:8688/webhook/jellyseerr` |
| Authorization Header | dezelfde waarde als `WEBHOOK_SECRET` |
| JSON Payload | de inhoud van [`jellyseerr-webhook.json`](jellyseerr-webhook.json) |
| Meldingstypes | wat je wilt; minimaal *Aanvraag in afwachting*, *Goedgekeurd*, *Beschikbaar* en *Afgewezen* |

Druk op **Test**: er moet een testmelding in het adminkanaal verschijnen.

> Gebruik de webhook **in plaats van** de ingebouwde Discord-agent van
> Jellyseerr. Anders krijg je elke melding twee keer.

Welk bericht gaat waarheen:

| Jellyseerr-melding | Adminkanaal | Aanvraagkanaal | DM aanvrager |
|---|:-:|:-:|:-:|
| Nieuwe aanvraag (wacht op goedkeuring) | ✅ met knoppen | | |
| Automatisch goedgekeurd | | ✅ | |
| Goedgekeurd | | ✅ | ✅ |
| Nu beschikbaar | | ✅ | ✅ |
| Afgewezen | ✅ | | ✅ |
| Reactie op probleem | ✅ | | ✅ aan de melder (niet als die zelf reageert) |
| Probleem opgelost of heropend | ✅ | | ✅ aan de melder |
| Mislukt, nieuw probleem, test | ✅ | | |

`ADMIN_CHANNEL_ID` leeg? Dan gaan adminberichten naar `REQUEST_CHANNEL_ID`.

Zet ook de meldingstypes voor problemen aan (*Probleem gemeld*, *Reactie*,
*Opgelost* en *Heropend*) als je wilt dat melders een DM krijgen bij updates.

Komt er niets binnen? Kijk in de log van de bot: een webhook met een verkeerde
Authorization-header staat daar als `Geweigerd: POST /webhook/jellyseerr ...`.
Staat er helemaal niets, dan heeft Jellyseerr de bot niet bereikt (verkeerde
URL, of de webhook-agent of het meldingstype staat uit).

### Geplande berichten

| Wat | Wanneer | Waar | Instelling |
|---|---|---|---|
| Nieuw in Jellyfin (met posters) | elke `DIGEST_DAY` om `REPORT_TIME`, of dagelijks | `DIGEST_CHANNEL_ID`, anders `ANNOUNCE_CHANNEL_ID` | `DIGEST=weekly`, `daily` of `off` |
| Inactieve Jellyfin-accounts | de 1e van de maand om `REPORT_TIME` | adminkanaal | `INACTIVE_DAYS` (0 = uit) |
| Lid heeft de server verlaten (of is gekickt/verbannen) | direct | `LEAVE_CHANNEL_ID`, anders adminkanaal | altijd aan |
| Iemand begint in Jellyfin een film of serie te kijken | binnen 30 seconden | `WATCHING_CHANNEL_ID` | leeg = uit; `WATCHING_IGNORE_USERS` slaat gebruikers over |

De tijden gelden in de tijdzone `TZ` (standaard `Europe/Amsterdam`). Posters
in het overzicht komen van `JELLYFIN_PUBLIC_URL`; die moet dus vanaf internet
bereikbaar zijn, anders blijven de plaatjes leeg.

Voor *begint te kijken* kijkt de bot elke 30 seconden naar de sessies in
Jellyfin (daarvoor zijn `JELLYFIN_URL` en `JELLYFIN_API_KEY` nodig). Alleen
films en series tellen, geen muziek. Kijkt iemand binnen 3 uur verder in
dezelfde film of serie, bijvoorbeeld de volgende aflevering of na een pauze,
dan volgt geen nieuwe melding. Wie al keek toen de bot startte, wordt niet
gemeld.

Bij een vertrek toont de bot hoe lang iemand lid was en welke rollen die had.
Had het lid een Jellyseerr-koppeling, dan staan er knoppen onder om het
Jellyfin-account uit te schakelen of te verwijderen. Gekoppelde leden die
vertrekken terwijl de bot offline is, meldt hij binnen een uur na de start.
Met *View Audit Log* ziet de bot ook wie iemand heeft gekickt of verbannen.

### 5. Meldingen van andere diensten (`/notify`)

```bash
curl -X POST http://<bot-host>:8688/notify \
  -H "Authorization: Bearer $WEBHOOK_SECRET" -H "Content-Type: application/json" \
  -d '{"title": "Minecraft", "message": "De server is weer online! 🦆", "color": "#57f287"}'
```

| Veld | |
|---|---|
| `title` / `message` | minstens één van de twee is verplicht |
| `channel_id` | standaard `ANNOUNCE_CHANNEL_ID` |
| `user_id` | stuurt een DM in plaats van een kanaalbericht |
| `mention_role_id` | pingt deze rol |
| `color` | `"#rrggbb"` of een getal |
| `url`, `image` | titel-link en thumbnail |

`GET /health` geeft `{"ok": true, "discord": true, "version": "1.7.0"}` als de
bot verbonden is. Handig voor monitoring; de Docker-image gebruikt het ook als
healthcheck.

Zet poort 8688 **niet** open naar internet: alleen Jellyseerr, je eigen
diensten en jijzelf (voor de beheerpagina) hoeven erbij.

## Ontwikkelen

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest pytest-aiohttp
.venv/bin/python -m pytest
```

De tests draaien zonder Discord en zonder echte Jellyseerr. Ze gebruiken een
nep-API en bootsen de placeholder-vervanging van Jellyseerr na.

## Bijwerken naar 1.10

Versie 1.10 voegt het updateoverzicht met knoppen toe. Zonder
`UPDATES_CHANNEL_ID` staat het uit en verandert er niets.

## Bijwerken naar 1.7

Versie 1.7 voegt `/report-outage` toe. Zonder `AGENT_URL` staat het uit en
verandert er niets. Om het te gebruiken: zet `AGENT_URL`, `AGENT_SECRET` en
eventueel `AGENT_ROLE_IDS` in `bot.env` (zie hierboven) en draai
`docker compose pull && docker compose up -d`.

## Bijwerken van 1.4 naar 1.5

Versie 1.5 brengt moderatie, chatten met een lokale AI en de beheerpagina.
Alles blijft werken zonder iets aan te passen; om de nieuwe functies te gebruiken:

1. Geef de rol van de bot de nieuwe rechten: *Moderate Members*, *Kick
   Members*, *Ban Members*, *Manage Messages*, *Manage Channels*, *Read Message
   History*, *Add Reactions* en *Attach Files*. Opnieuw uitnodigen hoeft niet.
   Sleep de rol van de bot boven de leden die hij moet kunnen modereren.
2. Beheerpagina: zet `ADMIN_PASSWORD` in `bot.env` en open
   `http://<bot-host>:8688/admin`.
3. Optioneel: `AI_URL` en `AI_MODEL` voor de lokale AI, `MOD_ROLE_IDS` en
   `MOD_LOG_CHANNEL_ID` voor moderatie, en `MESSAGE_CONTENT_INTENT=true` (plus
   de intent in het Developer Portal) om in kanalen alles mee te lezen. Zie
   `bot.env.example`.
4. `docker compose pull && docker compose up -d`.

## Releases

Elke push naar `main` wordt getest en als `:main` naar ghcr.io gezet. Nieuwe
functies gaan eerst naar de branch `beta`; elke push daarheen wordt `:beta`.
Om die ontwikkelversie te testen, zet je in `compose.yaml` de image op
`ghcr.io/yellowducky26/ducky-craft-bot:beta` en draai je
`docker compose pull && docker compose up -d`. Terug naar de gewone versie: weer
`:latest`. Een release maak je door een versietag te pushen:

```bash
git tag -a v1.6.0 -m "v1.6.0"
git push origin v1.6.0
```

GitHub Actions draait dan de tests, bouwt de image (`:1.6.0`, `:1.6`, `:1` en
`:latest`) en maakt een release op GitHub met de commits sinds de vorige versie
en het `docker pull`-commando. Een tag als `v1.6.0-rc.1` wordt een pre-release
en verandert `:latest` niet.

Versienummers volgen [SemVer](https://semver.org/lang/nl/): **patch**
(`1.0.1`) voor bugfixes, **minor** (`1.1.0`) voor nieuwe functies, **major**
(`2.0.0`) als je bij het updaten iets moet aanpassen, zoals een hernoemde
omgevingsvariabele.
