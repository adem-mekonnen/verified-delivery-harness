# Results (generated from ledger/, deploy/ and deliveries/)

## Cost and time per stage

| product | stage | model | runs | total ms | tokens | USD |
|---|---|---|---|---|---|---|
| larkspur-order-1 | discovery | google/gemini-3.5-flash | 10 | 1829352 | 150812 | 0.0000 |
| larkspur-order-1 | discovery | mistralai/mistral-5-flash | 3 | 656702 | 44933 | 0.0000 |
| larkspur-order-1 | examine | google/gemini-3.5-flash | 12 | 742273 | 277469 | 0.0000 |
| larkspur-order-1 | implement | deepseek/deepseek-v4.1-flash-1214 | 6 | 1671388 | 262316 | 0.0000 |
| larkspur-order-1 | implement | openai/gpt-5.4-nano | 45 | 1564757 | 535412 | 0.0000 |
| larkspur-order-1 | mold | google/gemini-3.5-flash | 10 | 83509 | 106565 | 0.0000 |
| larkspur-order-1 | mold | mistralai/mistral-5-flash | 2 | 663386 | 59429 | 0.0000 |
| larkspur-order-1 | mold | none | 1 | 461152 | 0 | 0.0000 |
| ping-app | examine | none | 3 | 2356682 | 0 | 0.0000 |
| ping-app | examine | qwen2.5-coder:3b | 3 | 1127601 | 6306 | 0.0000 |
| ping-app | implement | none | 1 | 244293 | 0 | 0.0000 |
| ping-app | implement | qwen2.5-coder:3b | 4 | 206553 | 4799 | 0.0000 |
| ping-app | mold | qwen2.5-coder:3b | 7 | 383464 | 5852 | 0.0000 |
| refund-desk | change | none | 3 | 8 | 0 | 0.0000 |
| refund-desk | deploy | none | 6 | 26644 | 0 | 0.0000 |
| refund-desk | discovery | none | 8 | 95383 | 0 | 0.0000 |
| refund-desk | report_live | none | 3 | 9078 | 0 | 0.0000 |
| refund-desk | test | none | 6 | 19 | 0 | 0.0000 |
| stay-desk | examine | gemini-3.5-flash | 2 | 282832 | 11823 | 0.0000 |
| stay-desk | implement | openai/gpt-oss-120b | 2 | 5399 | 4909 | 0.0000 |
| stay-desk | mold | gemini-3.5-flash | 2 | 327004 | 6472 | 0.0000 |
| stay-desk2 | examine | google/gemini-3.5-flash | 1 | 15109 | 6977 | 0.0000 |
| stay-desk2 | implement | deepseek/deepseek-v4.1-flash-1214 | 1 | 90485 | 19117 | 0.0000 |
| stay-desk2 | mold | mistralai/mistral-5-flash | 1 | 92945 | 12335 | 0.0000 |
| tg-demo | discovery | fake-mold | 4 | 516 | 100 | 0.0000 |
| tg-demo | examine | fake-examiner | 4 | 51 | 100 | 0.0000 |
| tg-demo | implement | fake-builder | 4 | 40 | 120 | 0.0000 |
| tg-demo | mold | fake-mold | 4 | 32 | 80 | 0.0000 |
| warranty-desk | mold | none | 1 | 348193 | 0 | 0.0000 |

## Per accepted change

| product | order | version | outcome | accepted | kept_version | elapsed_s | commit |
|---|---|---|---|---|---|---|---|
| larkspur-order-1 | larkspur-order-1 | 1.0.0 | release_ungated | False |  | 979 | `f4cdc2f77ffa`
| larkspur-order-1 | larkspur-order-1 | 1.0.0 | release_ungated | False |  | 403 | `f4cdc2f77ffa`
| larkspur-order-1 | larkspur-change-1 | 1.1.0 | release_ungated | True |  | 318 | `f4cdc2f77ffa`
| larkspur-order-1 | larkspur-order-1 | 1.0.0 | release_ungated | False |  | 418 | `f4cdc2f77ffa`
| larkspur-order-1 | larkspur-order-1 | 1.0.0 | release_ungated | False |  | 746 | `f4cdc2f77ffa`
| larkspur-order-1 | larkspur-change-1 | 1.1.0 | change_rejected | False | 1.0.0 | 459 | `f4cdc2f77ffa`
| larkspur-order-1 | larkspur-order-1 | 1.0.0 | release_ungated | False |  | 447 | `f4cdc2f77ffa`
| larkspur-order-1 | larkspur-change-1 | 1.1.0 | change_rejected | False | 1.0.0 | 260 | `f4cdc2f77ffa`
| larkspur-order-1 | larkspur-order-1 | 1.0.0 | release_ungated | False |  | 293 | `f4cdc2f77ffa`
| larkspur-order-1 | larkspur-change-1 | 1.1.0 | change_rejected | False | 1.0.0 | 150 | `f4cdc2f77ffa`
| stay-desk | stay-desk-a1b1e8 | 1.0.0 | release | False |  |  | `cdd07e00b954`
| stay-desk | stay-desk-919e2d | 1.1.0 | release | True |  |  | `5b4b24ee0a21`
| stay-desk2 | stay-desk2-666b1a | 1.0.0 | release | False |  |  | `1021668b8c6e`
| tg-demo | tg-demo-a34d86 | 1.0.0 | release | False |  | 4 | `f7dd4ba10f4b`
| tg-demo | tg-demo-chg-420535 | 1.1.0 | release | True |  | 3 | `dfcba06d8d17`
| tg-demo | tg-demo-687cb5 | 1.2.0 | release | True |  | 4 | `6dc5663918b7`
| tg-demo | tg-demo-chg-b8047f | 1.3.0 | release | True |  | 3 | `63ed6f477fa8`

## Per delivery (per run)

| run | deliveries | with_latency | avg ms | max ms | budget timeouts | deferred |
|---|---|---|---|---|---|---|
| 01a28e3c-efa6-72ca-946d-64df48e4b25c | 227 | 0 |  |  | 0 | 227
| 01a28e81-a700-7688-bbdf-54a3314788c1 | 97 | 0 |  |  | 0 | 97
| 01a28f80-d0e8-728e-a0f5-70a6f306a780 | 220 | 220 | 34 | 103 | 0 | 220
| 01a2901f-998f-7501-98d3-a7375f8c1c66 | 311 | 311 | 26 | 183 | 0 | 311
| 01a2917b-0d3c-710d-983f-2485d413404d | 239 | 239 | 26 | 89 | 0 | 239
| check-product_id | 1 | 0 |  |  | 0 | 0
| local | 34 | 0 |  |  | 0 | 4
| local-telegram | 34 | 34 | 113 | 265 | 0 | 10
| refund-desk | 4 | 0 |  |  | 0 | 0

## Routing changes

| product | stage | from | to | reason | effect (before -> after) |
|---|---|---|---|---|---|
| larkspur-order-1 | discovery | mistralai/mistral-5-flash | google/gemini-3.5-flash | model rotation/fallback or env override (no operator note recorded) | 218900 ms/14977 tok avg -> 182935 ms/15081 tok avg
| larkspur-order-1 | mold | mistralai/mistral-5-flash | none | model rotation/fallback or env override (no operator note recorded) | 331693 ms/29714 tok avg -> 461152 ms/0 tok avg
| larkspur-order-1 | mold | none | google/gemini-3.5-flash | model rotation/fallback or env override (no operator note recorded) | 461152 ms/0 tok avg -> 8350 ms/10656 tok avg
| larkspur-order-1 | implement | deepseek/deepseek-v4.1-flash-1214 | openai/gpt-5.4-nano | model rotation/fallback or env override (no operator note recorded) | 278564 ms/43719 tok avg -> 34772 ms/11898 tok avg
| larkspur-order-1 | implement | openai/gpt-5.4-nano | deepseek/deepseek-v4.1-flash-1214 | model rotation/fallback or env override (no operator note recorded) | 34772 ms/11898 tok avg -> 278564 ms/43719 tok avg
| larkspur-order-1 | implement | deepseek/deepseek-v4.1-flash-1214 | openai/gpt-5.4-nano | model rotation/fallback or env override (no operator note recorded) | 278564 ms/43719 tok avg -> 34772 ms/11898 tok avg
| ping-app | examine | qwen2.5-coder:3b | none | model rotation/fallback or env override (no operator note recorded) | 375867 ms/2102 tok avg -> 785560 ms/0 tok avg
| ping-app | examine | none | qwen2.5-coder:3b | model rotation/fallback or env override (no operator note recorded) | 785560 ms/0 tok avg -> 375867 ms/2102 tok avg
| ping-app | examine | qwen2.5-coder:3b | none | model rotation/fallback or env override (no operator note recorded) | 375867 ms/2102 tok avg -> 785560 ms/0 tok avg
| ping-app | implement | none | qwen2.5-coder:3b | model rotation/fallback or env override (no operator note recorded) | 244293 ms/0 tok avg -> 51638 ms/1199 tok avg

Delivery rows recorded before latency logging carry no ms; runs served after that change do.
Model calls made by a live app (free-text reading) are not yet in the ledger.
Costs are 0.0000 until plugins/pi_router/pricing.json has prices for the models used.
