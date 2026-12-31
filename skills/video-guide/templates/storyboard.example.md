# Storyboard — <Feature Name> (<guide-slug>)

- **Guide directory:** `guides/<guide-slug>/`
- **Final video:** `guides/<guide-slug>/<guide-slug>.mp4`
- **Target environment:** dev/test only — `<url or local page>` (never production without explicit authorisation)
- **Audience:** <who this is for>
- **Business purpose:** <why the feature exists, in 1–2 sentences>
- **Workflow demonstrated:** <one representative end-to-end workflow>

## Production settings

1920×1080 · 15 fps · voice `af_sarah` · speed 1.0 · H.264 CRF 20 `veryfast` · AAC · presentation: professional preset (pointer, zoom, highlight, captions, intro/outro)

## Scenes

| # | Scene | Narration (draft) | Browser actions | Expected behaviour | Est. duration | Test data / permissions |
|---|-------|-------------------|-----------------|--------------------|---------------|-------------------------|
| 1 | `<slug>` | "<narration text>" | hover/click `#…` | <visible result> | ~Xs | Fictional data; demo user |
| 2 | `<slug>` | "<narration text>" | type/select/click `#…` | <visible result> | ~Xs | Fictional data; demo user |
| 3 | `<slug>` | "<narration text>" | press `Control+K` · upload `<fictional file in the guide folder>` to `#…` · drag `#…` to `#…` (expect `#…`) · check/uncheck `#…` | <visible result> | ~Xs | Fictional data and files; demo user |

## Pronunciation

Narration above is what the captions show. List every term the voice is given differently, and any `spoken` override.

| Written (caption) | Spoken (voice only) | Where (guide / scene / beat) |
|-------------------|---------------------|------------------------------|
| `<term>` | `<how to say it>` | guide |

## Risks / open questions

- <credentials, environment, business-rule uncertainties — resolve before approval>

## Approval

- [ ] Storyboard approved by user (record date/initials, then set `approval.storyboard_approved: true` in `guide-config.json`)

Narration and recording proceed only after approval.
