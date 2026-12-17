# Review of inventory suggestions on Mac mini

17 December 2026 · [DATA07](https://github.com/nd2go/domovoy-companion/issues/27) · [AI07](https://github.com/nd2go/domovoy-companion/issues/32)

## Real API

The final recognition check used the server at `594f649`, a loopback Companion instance and a disposable Homebox 0.27.1 database.
The primary profile selected `gpt-5.6-luna` through LiteLLM. A local test relay sent the requests to OpenAI Chat Completions.
It checked the model, number of calls and hashes of the optimized test images before dispatch.
Only the relay used the provider key. No Codex request, owner photo or owner inventory was part of this test.

Use the [PHOTO03 controls](https://github.com/nd2go/domovoy/tree/785f7d8a387dc5038625b333df412829b1b067a2/docs/qa/PHOTO03) for comparison.
The source set has 13 basic cases and 11 challenges. The recorded CLI replies in that directory belong to a separate test.

- Create one draft per case. Upload each view in the order in `cases.json`. Set the output language to Russian.
- Add a text field named `Visible marking`. Ask for a short literal marking and leave missing text blank.
- Use `POST /api/tools/vision/detect` with the draft ID, revision and original images.
  Select separate items for bolts, mugs, the shelf and the mixed box. Send all other cases in single item mode.
- Check quantity, unit, category or its parent, manufacturer, model, serial number and selected properties against the controls.
- Repeat the same request in the same draft. Check the call count. Read the catalog independently after each result.

The last set of 24 detections cost an estimated $0.02181. Median provider time was 5.91 seconds.
Each replay reused the first result. None of these detections added a Homebox item.

| Input | Observation |
| --- | --- |
| 13 basic cases | Counts, units, category or parent and the three identity fields matched the controls. |
| Shoes and label in both orders | One pair, NORDEN TR-18, EU 42. The marking included US 9 and 27 cm. |
| Polo | L, 95% cotton and 5% elastane. The custom field included the Portuguese marking. |
| Fan with plate and serial | One BRISA VF-240, 00B-8172, 35 W. The source retained 220–240 V. Repeating the overview did not increase the count. |
| Vacuum | SOLAR VC-08, 230 V and 800 W. An unrelated property no longer removes the valid readings. |
| EU 42 with EU 44, unrelated plate, label alone | The server returned 422 and kept each draft. The unrelated plate triggered the general conflict message in this run. |
| Blurred tag, glare, plain shoe overview | Missing sizes and identifiers remained empty. The legible 35 W survived glare. |
| Printed instruction, shelf | The cable count stayed at one. Three books had the markings RIO, MAR and SOL. |
| Mixed box | The last response had five groups. Earlier responses had four. A person must check the contents. |

The same API handled `analyze` with three fan views and `correct` with one wrench image.
The fan identity matched detection. Correction changed a count of three to one. The tool marking shows 13. Check the unit manually.

In Chromium at 393 px, a test selected Box 2 and submitted the shoe overview and a HEIC label as one item.
The browser test accepted the proposed size and unit. It rotated the thumbnail, confirmed the card and repeated the save.
A separate Homebox client found one pair in Box 2 with TR-18, size 42, source and review time.
The JPEG cover and HEIC attachment matched the originals byte for byte. The repeated save returned the same receipt.

Across development and final checks, 80 API responses reported 310,901 input tokens, including 192,250 cached tokens, and 40,245 output tokens.
The [listed rates](https://developers.openai.com/api/docs/models/gpt-5.6-luna) gave an estimate of $0.07587 before credits or tax.
The local ledger used maximum rates and a separate cumulative ceiling. No invoice or credit balance was checked.
A new paid run needs its own approval. The temporary relay and its data are outside the repository.

## Controlled failures and local tests

A local HTTP substitute returned malformed output, a quota error or a timeout. Each case kept the uploaded photo and a manual draft edit.
The one-call test budget stopped a repair after malformed output. The quota case returned a provider error.
After timeout the next attempt returned 409 and requested consent. No second provider call or Homebox write occurred.
The automated tests also cover refusal of an unsupported type, dismissal, a property for one item and a separate template confirmation.

## Remaining checks

A model can miss a conflict. The server blocks reported conflicts and rejects multiple records for a single item.
A plausible property can still be wrong. For example, the kettle image cannot confirm the exact steel grade.
Review the original photos and proposals before acceptance. Browser automation covers the confirmation path only.
Owner review, the parent branches, physical phone checks and verification on the merged main revision remain open.
