# Liquid clustering matrix — run 20261223-060737-88a8

- Statements: 10602 (0 failed), history matched 10602
- Result-cache hits: 0 (must be 0)
- Answer mismatches across layouts/warehouses: 0 of 440 keys

## Physical layout at run time

| table | layout | clustering columns | auto | files | size MB | mean file MB |
|---|---|---|---|---:|---:|---:|
| invoices | off | [] | false | 11 | 401 | 36.4 |
| spend | off | [] | false | 13 | 443 | 34.1 |
| journal | off | [] | false | 67 | 2,155 | 32.2 |
| monthly | off | [] | false | 3 | 130 | 43.4 |
| invoices | manual | ["customer_id"] | false | 8 | 1,084 | 135.5 |
| spend | manual | ["customer_id"] | false | 8 | 937 | 117.1 |
| journal | manual | ["customer_id"] | false | 64 | 3,415 | 53.4 |
| monthly | manual | ["customer_id"] | false | 1 | 131 | 130.8 |
| invoices | auto | ["customer_id","invoice_id"] | true | 14 | 768 | 54.9 |
| spend | auto | ["customer_id"] | true | 15 | 553 | 36.9 |
| journal | auto | ["customer_id"] | true | 64 | 1,326 | 20.7 |
| monthly | auto | [] | true | 4 | 129 | 32.2 |

## Sequential, serverless (median of 60 per cell)

| query | table | filter | off server ms | off files read | off MB read | manual server ms | manual files read | manual MB read | auto server ms | auto files read | auto MB read |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| invoice | invoices | invoice | 130 | 11 | 415.9 | 212 | 8 | 1,087.6 | 191 | 4 | 232.3 |
| aging | invoices | customer | 212 | 11 | 415.5 | 370 | 1 | 102.8 | 292 | 4 | 157.3 |
| receivable_kpi | invoices | customer | 192 | 11 | 415.5 | 257 | 1 | 98.6 | 302 | 4 | 157.2 |
| spend | spend | customer | 192 | 13 | 469.9 | 236 | 1 | 48.9 | 158 | 1 | 17.5 |
| pnl | journal | customer | 300 | 67 | 2,258.2 | 284 | 1 | 38.6 | 205 | 1 | 17.9 |
| cash_flow | journal | customer | 313 | 67 | 2,258.2 | 294 | 1 | 38.6 | 218 | 1 | 17.9 |
| revenue | monthly | customer | 197 | 3 | 67.9 | 204 | 1 | 66.4 | 189 | 4 | 67.6 |
| variance | monthly | customer | 201 | 3 | 90.5 | 214 | 1 | 91.0 | 197 | 4 | 90.0 |
| month_close | invoices | month | 150 | 1 | 38.9 | 224 | 8 | 735.1 | 205 | 14 | 606.5 |

## Sequential, rt (median of 60 per cell)

| query | table | filter | off server ms | off files read | off MB read | manual server ms | manual files read | manual MB read | auto server ms | auto files read | auto MB read |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| invoice | invoices | invoice | 11 | 11 | 36.7 | 18 | 8 | 130.7 | 13 | 4 | 48.9 |
| aging | invoices | customer | 18 | 11 | 400.4 | 35 | 1 | 102.2 | 23 | 4 | 155.9 |
| receivable_kpi | invoices | customer | 19 | 11 | 400.3 | 13 | 1 | 98.1 | 17 | 4 | 155.9 |
| spend | spend | customer | 18 | 13 | 442.1 | 30 | 1 | 48.4 | 22 | 1 | 17.3 |
| pnl | journal | customer | 35 | 67 | 2,077.7 | 79 | 1 | 38.4 | 44 | 1 | 17.6 |
| cash_flow | journal | customer | 32 | 67 | 2,077.7 | 75 | 1 | 38.4 | 42 | 1 | 17.6 |
| revenue | monthly | customer | 13 | 3 | 67.1 | 13 | 1 | 66.1 | 14 | 4 | 66.5 |
| variance | monthly | customer | 16 | 3 | 89.4 | 15 | 1 | 90.5 | 16 | 4 | 88.8 |
| month_close | invoices | month | 29 | 1 | 37.4 | 29 | 8 | 731.6 | 27 | 14 | 601.3 |

## Burst (closed loop)

| warehouse | layout | rep | requests | sessions | failed | wall s | QPS | client p50 ms | client p95 ms | queue p50 ms | task s |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| rt | auto | 0 | 400 | 16 | 0 | 2.012 | 198.8 | 62 | 151 | 0 | 49.0 |
| rt | auto | 1 | 400 | 16 | 0 | 1.945 | 205.7 | 60 | 158 | 0 | 49.7 |
| rt | auto | 2 | 400 | 16 | 0 | 2.112 | 189.4 | 60 | 142 | 0 | 46.6 |
| rt | manual | 0 | 400 | 16 | 0 | 2.767 | 144.6 | 65 | 169 | 0 | 50.7 |
| rt | manual | 1 | 400 | 16 | 0 | 2.361 | 169.4 | 71 | 177 | 0 | 55.9 |
| rt | manual | 2 | 400 | 16 | 0 | 2.228 | 179.5 | 66 | 150 | 0 | 48.9 |
| rt | off | 0 | 400 | 16 | 0 | 2.235 | 179.0 | 78 | 163 | 0 | 93.6 |
| rt | off | 1 | 400 | 16 | 0 | 2.091 | 191.3 | 70 | 149 | 0 | 86.4 |
| rt | off | 2 | 400 | 16 | 0 | 2.03 | 197.0 | 71 | 154 | 0 | 82.9 |
| serverless | auto | 0 | 400 | 16 | 0 | 8.578 | 46.6 | 314 | 473 | 6 | 84.5 |
| serverless | auto | 1 | 400 | 16 | 0 | 7.153 | 55.9 | 256 | 407 | 6 | 74.5 |
| serverless | auto | 2 | 400 | 16 | 0 | 6.964 | 57.4 | 251 | 389 | 6 | 74.8 |
| serverless | manual | 0 | 400 | 16 | 0 | 17.893 | 22.4 | 346 | 2,652 | 7 | 139.3 |
| serverless | manual | 1 | 400 | 16 | 0 | 10.338 | 38.7 | 325 | 977 | 6 | 112.6 |
| serverless | manual | 2 | 400 | 16 | 0 | 8.869 | 45.1 | 295 | 437 | 6 | 91.6 |
| serverless | off | 0 | 400 | 16 | 0 | 12.382 | 32.3 | 365 | 1,303 | 6 | 284.3 |
| serverless | off | 1 | 400 | 16 | 0 | 10.334 | 38.7 | 382 | 591 | 6 | 246.7 |
| serverless | off | 2 | 400 | 16 | 0 | 9.006 | 44.4 | 339 | 501 | 6 | 243.1 |
