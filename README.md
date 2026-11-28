# DripCheck

DripCheck helps ticketing marketplaces check what shoppers see before they pay. It follows a synthetic checkout to order review, records the advertised price, booking fee and review total, then reruns the same booking after a correction.

On the broken fixture H saw £40 on the listing and £43 at review. On the corrected build H saw £43 on both screens. A separate Zendesk sandbox run opened one case on the finding and solved that same case after the matched rerun. The recorded video shows these results.

[Watch the 1:57 hackathon demo](https://drive.google.com/file/d/1CaGLsyc6aMbRkPz_co3iSWFiUecQJSmK/view)

## Try the checkout demo

Use Python 3.10 or later and a browser. The manual walkthrough uses the included synthetic storefront and runs with `HAI_API_KEY` unset.

```sh
git clone https://github.com/wjason00/dripcheck.git
cd dripcheck
python dripcheck_demo.py --port 54742
```

If port 54742 is already in use, pass `--port 0`.

1. Open the address printed by the server ([http://127.0.0.1:54742/](http://127.0.0.1:54742/) by default) and click **Run checkout check**.
2. In the storefront, click **Choose tickets**, **Add to basket**, then **Continue to partner checkout**. The console shows **Flag (£40 → £43)** because the £3 mandatory fee first appears at order review.
3. Click **Rerun after fix** and follow the same three steps. The console shows **Clear (£43 → £43)** because the listing now includes the fee.

Use **Listing** and **Order review** to inspect the two screens after either run. The checkout stops at order review, and completed runs write receipts under `demo-evidence/`.

## What the hackathon build demonstrates

| Capability | Evidence and scope |
| --- | --- |
| H checkout and replay | The release console runs a matched broken and corrected synthetic booking. H stops at order review and returns six structured fields. |
| Price verifier | The console checks the hosted browser's actions and fields against the known fixture. A separate deterministic verifier checks checkout HTML for matching prices and mandatory fee evidence. Replaying the expanded synthetic fixture set matched 92/92 expected verdicts on the patched verifier. In the separate hosted extraction audit, 88 of 92 completed sessions matched all nine fields. |
| Zendesk | The optional sandbox workflow opens a ticket for a verified finding, appends the rerun evidence, and solves that same ticket when its matched correction clears. |

## Separate experiments and recorded demos

- **Public screening.** A separate screen attempted 1,000 public pages, found 410 booking leads and ranked 100 follow-ups using rules. Order-review verdicts were outside the screen. H separately followed one public Stage Door booking from £20 on the listing to £22 in the cart, where it stopped.
- **Cognee.** A separate workspace trial retrieved the matching synthetic Flag and Clear with their evidence. A second eight-record trial retrieved the four records that matched its query. The stage clip shows real public pages from that screen, category rates from a 2023 UK government study (Cognee ranked seven rows we supplied) and three observed basket price rises.
- **ElevenLabs.** Generated narration accompanies the recorded synthetic checkout, Stage Door preview and illustrative screening clip. Live voice briefings are a proposed console option.
- **AWS and incident.io.** Versioned S3-compatible receipt storage was exercised in local emulation. Hosted scheduling and incident escalation are proposed.

## Run with H's hosted browser

Make a configured `ngrok` executable available on your PATH and supply your own H Agents API key through `HAI_API_KEY`. Start the same console and use the two checkout buttons. The temporary tunnel exposes the synthetic storefront while H runs. The console compares H's six returned fields with known fixture evidence before showing Flag or Clear. Once both runs have verified, **Play recorded H pair** replays the saved runs.

Zendesk syncing is optional. To use your own sandbox, configure `DRIPCHECK_ZENDESK_SUBDOMAIN`, `DRIPCHECK_ZENDESK_CLIENT_ID`, `DRIPCHECK_ZENDESK_CLIENT_SECRET` and `DRIPCHECK_ZENDESK_REQUESTER_ID`, then start the console with `--zendesk`. The sandbox sync preserves the finding and matched-correction evidence on one case.

The verifier is scoped to the known synthetic booking. Missing, blocked or inconsistent fixture evidence is reported as Needs review. The first merchant pilot and a general policy check remain follow-up work.

## Check the verifier

```sh
python -m unittest
python dripcheck_local.py
```

The second command runs ten synthetic checkout cases and writes a receipt under `evidence/`.

[H Agents API documentation](https://hub.hcompany.ai/) · [Demo concert photo on Unsplash](https://images.unsplash.com/photo-1506157786151-b8491531f063) · [Unsplash licence](https://unsplash.com/license)
