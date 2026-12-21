# ☕ The Flat White Index
### What café menus say about gentrification in Vienna

<!-- Replace every _italic placeholder_ below. Do NOT put the app password or any key in this file. -->

## Team

| Member | Role | AWS services owned |
|---|---|---|
| Daryna Tkachenko | Data scientist: pipeline, extraction check, index, notebook | Textract, Bedrock (Nova Lite), S3 |
| _Vlodko's full name_ | Business analyst: research question, data collection rules, rent data, write-up | Comprehend, Translate |

## App

**https://_your-app-name_.streamlit.app** (login required)

The app has two tabs. **📸 Add a café**: upload a menu, the app runs it through five AWS steps, we check the values and save them. **📊 Results**: all saved cafés with quick charts. The **🔧 Under the hood** panel at the bottom lists every AWS call with service, operation, request ID, latency and estimated cost.

## Problem

When a neighbourhood gentrifies, the cafés change before the official statistics do. [Glaeser, Kim and Luca (2018)](https://www.nber.org/papers/w24952) combined Yelp and Census data for US ZIP codes and found that the local business landscape is a leading indicator of house prices: each new Starbucks in a ZIP code went with about 0.5% higher house prices. In Vienna the story would look like this: old-school places close, and third-wave coffee bars with flat whites, oat milk and avocado toast open.

**Our question: can café menus show which Vienna districts are gentrifying?** We build a "Flat White Index" per district from three things on the menu (coffee price, "hipster signals", share of specialty cafés) and compare it with rents. The most interesting districts are the ones whose cafés are hipper than their rent suggests: they might be next.

Sub-questions:
- How much more does a cappuccino cost in some districts than in others?
- Where do traditional Kaffeehäuser still dominate, and where have specialty cafés taken over?
- What is the oat milk premium?

## Data

- **Café menus:** _N_ cafés in 7 districts (1, 2, 7, 9, 10, 15, 19), collected on _date_. For each district we searched Google Maps for "Café 10X0 Wien" and took the **first 4 results that had a readable menu** (on the café's website or in the Google Maps "Menu" tab). We used this fixed rule so we wouldn't cherry-pick hip or traditional places. Chains count if they came up. The menus are stored in our S3 bucket (`raw/menus/`), not in this repo, because they belong to the cafés.
- **Rents:** average asking rent per m² for old buildings (Altbau) by district, from the [immopreise.at price table (Der Standard, December 2025)](https://images.derstandard.at/upload/imagesanzeiger/immopreise/pdf/2025/12/Immobilienpreise%20Wohnungen%20Altbau%20Miete%20Wien%202025-12.pdf). Saved in [`data/district_rent.csv`](data/district_rent.csv).
- **The cleaned café data** (one row per café, after our manual check) is in [`data/cafes.csv`](data/cafes.csv).

Why these districts: they cover the range we expected, from the tourist centre (1) and a wealthy suburb (19) to an already hip district (7), districts often described as "up and coming" (2, 15), a university area (9) and a working-class district (10).

## Method

```
menu photo ──► S3 (raw)  ──► Textract ──► Comprehend ──► Translate ──► Comprehend ──► Bedrock ──► we check ──► S3 (processed)
                             read text    language       DE → EN       key phrases     JSON         & fix
```

| Step | Service | What it does |
|---|---|---|
| 1 | **S3** | Stores every original menu (`raw/menus/`), every checked café as JSON (`processed/cafes/`) and the app's call log (`logs/`). |
| 2 | **Textract** (`detect_document_text`) | Reads the text of the menu photo or screenshot. |
| 3 | **Comprehend** (`detect_dominant_language`) | Detects the menu's language. An English-only menu in Vienna is one of our hipster signals. |
| 4 | **Translate** (`translate_text`) | Translates German menus to English, so the key phrases are comparable. |
| 5 | **Comprehend** (`detect_key_phrases`) | Pulls the key phrases ("oat milk", "apple strudel", "single origin"). |
| 6 | **Bedrock**, Nova Lite (`converse`) | Turns the messy menu text into clean JSON: café type, prices of espresso / cappuccino / melange / flat white / latte, oat milk surcharge, and true/false for oat milk, avocado toast, matcha, filter coffee and traditional dishes. `temperature=0`. |
| 7 | **Us** | We check every value against the menu in the app and fix mistakes before saving. Both versions are saved, which gives us Bedrock's accuracy for free. |

**Analysis** ([`analysis.ipynb`](analysis.ipynb)):
- **Coffee price** per café = cappuccino, or melange if there is no cappuccino (traditional cafés often only list the melange).
- **Hipster score** per café, 0-6: one point each for flat white, oat milk, avocado toast, matcha, filter coffee and an English menu. Equal weights on purpose: we have no data to say one signal matters more.
- **Flat White Index** per district = the average of three z-scores: median coffee price, mean hipster score and share of specialty cafés. We used equal weights instead of PCA, because PCA weights estimated from 7 districts would mostly fit noise.

## Results

_After running the notebook, paste the tables from section 13 and write 1-2 sentences under each chart._

### 1. The Flat White Index by district
![Flat White Index](figures/02_flat_white_index.png)

_Paste the districts table here._

_1-2 sentences: which district tops the index, which is at the bottom._

### 2. Expensive rent, hip coffee?
![Index vs rent](figures/03_index_vs_rent.png)

_1-2 sentences: the correlation, and which districts are above the line (hipper than their rent) and below it._

### 3. What a cappuccino costs
![Coffee price by district](figures/01_coffee_price_by_district.png)

### 4. Kaffeehaus vs third wave
![Café types](figures/04_cafe_types.png)

### 5. The oat milk premium
![Oat milk premium](figures/05_oat_milk_premium.png)

### 6. How accurate was Bedrock at reading menus?

_Paste the accuracy table here._

_1-2 sentences: overall accuracy, and which field it got wrong most often._

## Conclusion

_3-5 sentences:_
- _What did you find: does the index follow rent?_
- _The headline: "District X has the hipster cafés of a district that is €Y/m² more expensive"._
- _How reliable is Bedrock for this kind of extraction (from the accuracy table)?_
- _Limitations: 4 cafés per district is a small sample, one snapshot in time (not a trend), Google Maps' ranking decides which cafés we saw, and the correlation is not causal._

## Costs

Estimated with the price table in the app (`PRICES` in [`streamlit_app.py`](streamlit_app.py)) and the call log, summed in section 12 of the notebook. Includes our test runs.

| Service | What we used | Calls | Estimated cost |
|---|---|---|---|
| Textract | _N_ menu pages × $0.0015 | _N_ | $_ |
| Comprehend | language + key phrases, ~_N_ characters per menu | _N_ | $_ |
| Translate | ~_N_ characters × $15 per 1M | _N_ | $_ |
| Bedrock (Nova Lite) | ~_N_ input + _N_ output tokens per menu | _N_ | $_ |
| S3 | PUT / LIST / GET requests (storage is a few MB) | _N_ | $_ |
| **Total** | | **_N_** | **$_** (budget: $5) |
