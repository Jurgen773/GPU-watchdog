# GPU Watchdog (0 AI)

Rychlý deterministický hlídač rozbalených, zánovních a akčních grafických karet (**RTX 5070**, **RTX 5070 Ti**, **RX 9070 XT**) napříč přístupnými českými e-shopy (**Mironet.cz**, **Suntech.cz** přímo z GitHub Actions + **Datart.cz** pro lokální běh z ČR + volitelný oficiální Apify REST API modul pro Alza.cz).

- **0 AI, 0 nákladů:** 100 % Python bez Gemini/OpenAI volání — běží během pár sekund i 4× za hodinu.
- **Anti-Fake-Discount filtr:** každou rozbalenou/zánovní kartu srovnává nejen s původní cenou modelu, ale hlavně s **nejlevnější NOVOU kartou téhož čipu** napříč e-shopy.
- **Plně nastavitelný a česky popsaný [`config.yaml`](config.yaml):** upravíš snadno i z mobilu přímo na GitHubu.
- **Nulový spam:** deduplikace v `state.json` (upozorní jen na nový kus, zlevnění nebo návrat skladem) a **0 prázdných git commitů**, když se nic nezmění.

## Kompatibilita e-shopů (GitHub Actions US IP vs. lokální česká IP)

| E-shop | GitHub Actions (US IP) | Lokální běh z ČR (Windows / Raspberry Pi) |
| --- | --- | --- |
| **Suntech.cz** | ✅ Funguje napřímo (~3 s) | ✅ Funguje napřímo |
| **Datart.cz** (včetně Rozbaleno/Zánovní 24m) | ❌ Geo-blokace US IP (`ConnectTimeout`) | ✅ Funguje napřímo |
| **Mironet.cz** (včetně Rozbaleno/Výprodej) | ❌ CAPTCHA z US IP | ✅ Funguje napřímo |
| **Alza.cz** | ❌ Cloudflare `403` (jen přes volitelný `alza_apify`) | ❌ Cloudflare `403` |

*Ve výchozím `config.yaml` je pro bezchybný běh na GitHub Actions zapnutý `suntech: enabled: true` a `datart`/`mironet` jsou `false`. Pokud watchdog spustíš lokálně z české IP (např. přes Windows Plánovač úloh), stačí v `config.yaml` přepnout `datart` a `mironet` na `true`.*

## Nastavení GitHub Secrets (`Settings -> Secrets and variables -> Actions`)

| Secret | Povinný | Význam |
| --- | --- | --- |
| `GMAIL_USER` | Ano (pro e-mail) | Tvůj Gmail (stejný jako u `PC-bot`) |
| `GMAIL_APP_PASSWORD` | Ano (pro e-mail) | 16znakové App Password pro Gmail SMTP |
| `ALERT_EMAIL_TO` | Ne | Jiný cílový e-mail (výchozí = `GMAIL_USER`) |
| `NTFY_TOPIC` | Ne | Tajný topic pro instantní push přes `ntfy.sh` |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | Ne | Pro instantní Telegram notifikace |
| `APIFY_API_TOKEN` | Ne | Pouze pokud zapneš volitelný `alza_apify` modul |

## Nastavení `cron-job.org` (4× za hodinu)

- **URL:** `https://api.github.com/repos/Jurgen773/GPU-watchdog/actions/workflows/watchdog.yml/dispatches`
- **Method:** `POST`
- **Headers:**
  - `Authorization: Bearer <tvůj_GitHub_PAT_s_právem_actions_write>`
  - `Accept: application/vnd.github+json`
  - `Content-Type: application/json`
- **Body:**
  ```json
  {"ref": "main"}
  ```
- **Schedule:** každých 15 minut (např. `:00, :15, :30, :45` mezi `07:00` a `23:00`).

## GitHub Pages dashboard (volitelně)

V `Settings -> Pages` nastav **Deploy from a branch → `main` / `/docs`**. Stránka pak automaticky ukazuje aktuálně nalezené rozbalené/akční kusy, nejlevnější nové ceny čipů, 30denní cenové dno i tvé aktuální limity z `config.yaml`.
