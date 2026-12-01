# Tech stack: Domain Ops MCP

Wersja: 0.1 · Data: 2026-12-01 · Powiązany dokument: `prd.md`

Stack jest celowo mały: jedna biblioteka do MCP, jedna do walidacji, standardowa baza i standardowe narzędzia jakości. Każdy element da się wyjaśnić na rozmowie w jednym zdaniu.

## Rdzeń

| Obszar | Wybór | Dlaczego |
| --- | --- | --- |
| Język | Python 3.13 | Stabilny, wspierany przez wszystkie zależności, nowoczesne typowanie |
| Menedżer projektu | `uv` | Jedno narzędzie do środowiska, zależności, lockfile'a i uruchamiania; szybki w CI i Dockerze |
| MCP | Oficjalne SDK `mcp` 2.x (`MCPServer`), wersja przypięta `mcp>=2.3,<3` | Oficjalna implementacja, obsługuje specyfikację 2026-07-28 oraz starszych klientów; stdio i Streamable HTTP |
| Walidacja | Pydantic v2 (`model_config = ConfigDict(extra="forbid")`) | Schematy wejścia narzędzi, generowanie JSON Schema dla modelu, odrzucanie nieznanych pól |
| Konfiguracja | `pydantic-settings` | Typowana konfiguracja ze zmiennych środowiskowych i `.env` |
| HTTP (RDAP, DoH) | `httpx` (async) | Timeouty, asynchroniczność, łatwe mockowanie w testach |
| Walidacja DNS | `ipaddress` (stdlib), `idna` | Poprawność adresów IP i normalizacja domen z polskimi znakami |
| Baza danych | SQLite przez `sqlite3` (stdlib), schemat w pliku SQL | Zero infrastruktury, transakcje wystarczają do propose/apply/rollback |
| Logi i audyt | `structlog` (JSON) + tabela `audit_log` w SQLite | Logi czytelne maszynowo, audyt zmian ze stanem przed i po |

Wcześniej używany `FastMCP` z SDK v1 został w v2 przemianowany na `MCPServer`. Osobny projekt `fastmcp` (wersja 4.x) też istnieje, ale nie jest potrzebny: oficjalne SDK wystarcza i ma mniej zależności.

## Źródła danych zewnętrznych

| Dane | Źródło | Uwagi |
| --- | --- | --- |
| Rejestracja domeny | RDAP przez bootstrap `https://rdap.org/domain/<domena>` | Publiczne, bez klucza; dane kontaktowe pomijane |
| Rekordy DNS w internecie | DNS-over-HTTPS, JSON API Cloudflare (`https://cloudflare-dns.com/dns-query`, nagłówek `accept: application/dns-json`) | Publiczne, bez klucza |
| Strefy „hostingu” | Lokalna baza SQLite z danymi seed | Fikcyjni klienci i domeny |

## Transport i uwierzytelnienie

| Tryb | Transport | Tożsamość klienta |
| --- | --- | --- |
| Lokalny (Claude Code, MCP Inspector) | stdio | Token z `DOMAIN_OPS_TOKEN` mapowany na `customer_id` przy starcie |
| Zdalny (M4) | Streamable HTTP | Nagłówek `Authorization: Bearer <token>`, tokeny przechowywane jako hash w bazie |

Potwierdzenia zmian idą przez MCP elicitation. Jeśli klient jej nie obsługuje, zapis jest zablokowany.

## Jakość i testy

| Obszar | Narzędzie |
| --- | --- |
| Testy | `pytest`, `pytest-asyncio` (lub `anyio`), `pytest-cov` |
| Mockowanie HTTP | `respx` dla `httpx` |
| Testy przez protokół | Klient z SDK `mcp` w testach integracyjnych (in-memory) |
| Lint i formatowanie | `ruff` (lint + format) |
| Typy | `mypy --strict` dla `src/` |
| Hooki | `pre-commit`: ruff, mypy, wykrywanie sekretów (`detect-secrets` lub `gitleaks`) |
| Ręczne testy | MCP Inspector (`npx @modelcontextprotocol/inspector`) |

## Dostarczenie

| Obszar | Wybór |
| --- | --- |
| Kontener | Wieloetapowy `Dockerfile` na `python:3.13-slim` z `uv`, użytkownik nieuprzywilejowany, baza w wolumenie |
| Lokalnie | `docker compose up` dla trybu HTTP |
| CI | GitHub Actions: `uv sync --locked`, ruff, mypy, pytest z pokryciem, build obrazu. Akcje przypięte do SHA. |
| Zależności | `uv.lock` w repozytorium, Dependabot dla aktualizacji |

## Struktura repozytorium

```text
domain-ops-mcp/
├── .ai/
│   ├── prd.md
│   └── tech-stack.md
├── src/domain_ops/
│   ├── server.py          # MCPServer, rejestracja narzędzi i zasobów
│   ├── config.py          # pydantic-settings
│   ├── auth.py            # token → customer_id
│   ├── tools/
│   │   ├── lookup.py      # lookup_domain, resolve_dns
│   │   ├── zones.py       # list_my_domains, list_dns_records
│   │   └── changes.py     # propose / apply / rollback
│   ├── domain/
│   │   ├── models.py      # modele Pydantic rekordów i zmian
│   │   ├── validation.py  # reguły DNS (typy, wartości, CNAME, TTL)
│   │   └── limits.py      # limity zapytań i zmian
│   ├── clients/
│   │   ├── rdap.py
│   │   └── doh.py
│   ├── storage/
│   │   ├── schema.sql
│   │   ├── seed.sql
│   │   └── repository.py
│   └── audit.py
├── tests/
│   ├── unit/
│   ├── integration/       # przez klienta MCP
│   └── security/          # scenariusze złośliwe z PRD
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── uv.lock
├── .env.example
└── README.md
```

## Konwencje dla agentów AI piszących kod

- Każde narzędzie: model wejścia Pydantic, docstring opisujący dla modelu, kiedy go używać, oraz test pozytywny i negatywny.
- Logika domenowa w `domain/`, bez zależności od MCP. Narzędzia w `tools/` są tylko cienką warstwą.
- `customer_id` nigdy nie pojawia się w sygnaturze narzędzia.
- Żadnych zmian poza zakresem zadania. Nowa zależność wymaga uzasadnienia w opisie PR.
- Przed oddaniem zadania: `uv run ruff check`, `uv run mypy src`, `uv run pytest`.

## Do sprawdzenia przy starcie projektu

- Dokładne API `MCPServer` dla elicitation i kontekstu żądania w aktualnej wersji SDK (dokumentacja: https://py.sdk.modelcontextprotocol.io/).
- Czy używana wersja Claude Code obsługuje elicitation. Jeśli nie, do demo potwierdzeń użyć MCP Inspector.
