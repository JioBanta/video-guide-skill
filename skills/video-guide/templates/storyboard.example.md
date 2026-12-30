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

## Risks / open questions

- <credentials, environment, business-rule uncertainties — resolve before approval>

## Approval

- [ ] Storyboard approved by user (record date/initials, then set `approval.storyboard_approved: true` in `guide-config.json`)

Narration and recording proceed only after approval.
