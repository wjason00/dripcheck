# DripCheck

DripCheck helps ticketing marketplaces check what shoppers see before they pay. It follows a synthetic checkout to order review, records the advertised price, booking fee and review total, then reruns the same booking after a correction.

On the broken fixture H saw £40 on the listing and £43 at review. On the corrected build H saw £43 on both screens. A separate Zendesk sandbox run opened one case on the finding and solved that same case after the matched rerun. The recorded video shows these results.

[1:57 hackathon demo](https://drive.google.com/file/d/1CaGLsyc6aMbRkPz_co3iSWFiUecQJSmK/view)

## Run locally

Use Python 3.10 or later. The local demo has no third-party Python dependencies.

```sh
python dripcheck_local.py
python dripcheck_demo.py --port 54742
```

The first command runs ten synthetic cases and writes a local receipt under `evidence/`. The second serves the release console at `http://127.0.0.1:54742/`. With no H API key, use the checkout and rerun buttons to walk the local fixtures manually. The flow stops at order review.

## Run with H's hosted browser

Make a configured `ngrok` executable available on your PATH and supply your own H Agents API key through `HAI_API_KEY`. Start the same console and use the two checkout buttons. The temporary tunnel exposes the synthetic storefront while H runs. The console compares H's six returned fields with known fixture evidence before showing Flag or Clear.

Zendesk syncing is optional. To use your own sandbox, configure `DRIPCHECK_ZENDESK_SUBDOMAIN`, `DRIPCHECK_ZENDESK_CLIENT_ID`, `DRIPCHECK_ZENDESK_CLIENT_SECRET` and `DRIPCHECK_ZENDESK_REQUESTER_ID`, then start the console with `--zendesk`. The sandbox sync preserves the finding and matched-correction evidence on one case.

The verifier is scoped to the known synthetic booking. Missing, blocked or inconsistent fixture evidence is reported as Needs review. The first merchant pilot and a general policy check remain follow-up work.

[H Agents API documentation](https://hub.hcompany.ai/) ? [Demo concert photo on Unsplash](https://images.unsplash.com/photo-1506157786151-b8491531f063) ? [Unsplash licence](https://unsplash.com/license)
