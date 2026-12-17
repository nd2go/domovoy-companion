# API vision budget

Open Settings and select **Show usage** before a scan. The server shows the reservation per provider call, limits and warnings. Use **Recent calls** to check results and select a draft. Totals include all calls for your Homebox identity. A scan includes any JSON repair. The UTC day and month limits apply to all identities on this server. Each correction starts a new scan. Chat and CLI calls do not use this ledger.

Configure the server with `HBC_VISION_BUDGET`. The JSON below is a synthetic test with a zero daily limit. It does not configure credentials or activate a provider.

```json
{
  "price": {
    "model": "fixture",
    "input_nano": 1,
    "output_nano": 4,
    "max_input": 100,
    "max_output": 25
  },
  "request_nano": 230,
  "day_nano": 0,
  "month_nano": 1000,
  "warn_percent": 80
}
```

All amounts are integer billionths of one US dollar. Use the exact configured model ID. Check the provider's highest applicable per-token rates, maximum input including all images and the full output limit including reasoning. These bounds are operator inputs. They must cover the entire selected deployment. Do not use reduced rates for cached tokens, discounts or typical prompt lengths. Update the policy before changing prices or the endpoint. Keep a zero limit if these bounds are unknown. This estimate covers token charges only.

An omitted limit is off. Zero blocks dispatch. When any limit applies, the server refuses a model without a matching price. The request limit covers the first call and any repair. Each call reserves the sum of both maximum token counts times their respective rates before dispatch. The server replaces the reservation with an estimate from the provider token counts. A missing count or an uncertain result keeps the reservation. An unpriced call appears as unknown and blocks an active day or month limit in that period. Warnings use the configured percentage of each limit.

The ledger uses the Companion operational SQLite file. The API permits one active vision scan on the local filesystem. It does not retry transport errors or select a fallback. Only a local operator can reconcile a reservation. First verify the call ID, price basis and final token counts with the provider. Run the following in the same server environment and working directory. Replace the three example numbers with the verified call ID, input count and output count. Only use zero counts when the provider confirms no charge.

```sh
python -c 'from homebox_companion.ai.vision_budget import reconcile; reconcile(123, 10, 5)'
```

The operation refuses a busy server or a settled call. Refresh the usage view to confirm the amount. The provider invoice is authoritative.
