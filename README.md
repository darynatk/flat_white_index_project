# ☕ The Flat White Index
### What café menus say about gentrification in Vienna

## Team

| Member | Student ID | AWS services owned |
|---|---|---|
| Daryna Tkachenko | 2504685 | Textract, Bedrock (Nova Lite), S3 |
| Vlodko Demkiv | 2607735 | Comprehend, Translate, S3 |

## App

**https://flat-white-index-in-vienna.streamlit.app** (login required; login details provided in the moodle submission)

The app has two tabs: 
- **Add a café**: upload one or more menu pages, the app runs them through five AWS services, we check the values and save them.
- **Results**: all saved cafés with quick charts

- Additionally: the **under the hood** panel at the bottom lists every AWS call with service, operation, request ID, latency and estimated cost. A sidebar counts the calls per service and the session's total cost.

## Problem

When a neighbourhood gentrifies, the cafes can give some interesting information before the official statistics do. [Glaeser, Kim and Luca (2018)](https://www.nber.org/papers/w24952) combined Yelp and Census data for US ZIP codes and found that the local business landscape is a leading indicator of house prices: each new Starbucks in a ZIP code went with about 0.5% higher house prices. We argue that in Vienna the story would look like this: old-school places close, and third-wave coffee bars with flat whites, oat milk and avocado toast open.

**Our question, therefore, is: can cafe menus show which Vienna districts are gentrifying?** 

We build a "Flat White Index" per district from three things on the menu (coffee price, "hipster signals", share of specialty cafés) and compare it with rents. The most interesting districts to us are the ones whose cafés are hipper than their rent suggests: they might be next.

Sub-questions:
- How much more does a cappuccino cost in some districts than in others?
- Where do traditional Kaffeehäuser still dominate, and where have specialty cafés taken over?
- How much extra do cafés charge for oat milk instead of cow's milk?
  - Oat milk is a typical "new Vienna" product, so we expect hip districts to offer it more often. And if their customers expect it as normal, those cafés might charge less extra for it, or nothing at all.

## Data

- **Café menus:** 28 cafés, 4 in each of 7 districts (1, 2, 7, 9, 10, 15, 19), collected on 21 December 2026. We used a **purposive (non-probability) sample**: cafés were selected from current Vienna café guides ([Falter](https://www.falter.at/lokalfuehrer), [Falstaff](https://www.falstaff.com), [1000things](https://www.1000thingsmagazine.com))to cover, in each district, its well-known traditional coffee house, its specialty cafés and its neighbourhood cafés. The original menu pages are stored in our S3 bucket (`raw/menus/`), not in this repo, because they belong to the cafés.
- **Rents:** average asking rent per m² for old buildings (Altbau) by district, from the [immopreise.at price table (Der Standard, December 2025)](https://images.derstandard.at/upload/imagesanzeiger/immopreise/pdf/2025/12/Immobilienpreise%20Wohnungen%20Altbau%20Miete%20Wien%202025-12.pdf). Saved in [`data/district_rent.csv`](data/district_rent.csv).
- **The cleaned café data** (one row per café, after our manual check) is in [`data/cafes.csv`](data/cafes.csv).

#### Limitations of the data

- Because the cafés were selected deliberately, the sample is not representative of all cafés in a district, and the results cannot be generalised to all of a district's cafés. In particular, the share of specialty cafés is partly determined by our sampling decisions and should be read with caution. The Flat White Index should therefore be read as a description of each district's *notable* cafés, not of every café in the district.
- When a café had no menu with prices online, we replaced it with another café from the same district.
- Some menus came from [speisekarte.de](https://www.speisekarte.de), whose pages were last updated in autumn 2025. Those prices may be up to a year old and may have risen since.

Why these districts: they cover the range we expected, from the tourist centre (1) and a wealthy suburb (19) to an already hip district (7), districts often described as "up and coming" (2, 15), a university area (9) and a working-class district (10).


## Method

```
menu pages ──► S3 (raw) ──► Textract ──► Comprehend ──► Comprehend ──► Translate ──► Bedrock ──► we check ──► S3 (processed)
                            read text    language       key phrases    phrases → EN   JSON         & fix
```

| Step | Service | What it does |
|---|---|---|
| 1 | **S3** | Stores every original menu page (`raw/menus/`), every checked café as JSON (`processed/cafes/`) and the app's call log (`logs/`). |
| 2 | **Textract** (`detect_document_text`) | Reads the text of each menu page (screenshots, or PDFs split into pages). |
| 3 | **Comprehend** (`detect_dominant_language`) | Detects the menu's language. An English-only menu in Vienna is one of our hipster signals. |
| 4 | **Comprehend** (`detect_key_phrases`) | Pulls the key phrases straight from the German text ("Hafermilch", "Apfelstrudel", "single origin"). |
| 5 | **Translate** (`translate_text`) | Translates only the key phrase list to English, so cafés are comparable. At first we translated the whole menu, but at $15 per 1M characters that cost ~$0.10 per café, so we switched to translating only the phrases. |
| 6 | **Bedrock**, Nova Lite (`converse`) | Turns the messy menu text into clean JSON: café type, prices of espresso / cappuccino / melange / flat white / latte, oat milk surcharge, and true/false for oat milk, avocado toast, matcha, filter coffee and traditional dishes. `temperature=0`. |
| 7 | **Us** | We check every value against the menu in the app and fix mistakes before saving. Both versions are saved, which gives us Bedrock's accuracy for free. |

All AWS calls go to **eu-west-1** (set with the AWS_DEFAULT_REGION secret); the only Bedrock model used is eu.amazon.nova-lite-v1:0.

**Analysis** ([`analysis.ipynb`](analysis.ipynb)):
- **Coffee price** per café = cappuccino, or melange if there is no cappuccino (traditional cafés often only list the melange).
- **Hipster score** per café, 0-6: one point each for flat white, oat milk, avocado toast, matcha, filter coffee and an English menu. Equal weights on purpose: we have no data to say one signal matters more.
- **Flat White Index** per district = the average of three z-scores: median coffee price, mean hipster score and share of specialty cafés. 0 is an average district in our sample. We used equal weights instead of PCA, because PCA weights estimated from 7 districts would mostly fit noise.

## Results

### 1. The Flat White Index by district
![Flat White Index](figures/02_flat_white_index.png)

| district                |   cafes |   median_coffee_price |   mean_hipster_score |   share_specialty |   rent_eur_m2 |   flat_white_index |
|:------------------------|--------:|----------------------:|---------------------:|------------------:|--------------:|-------------------:|
| 15 Rudolfsheim-Fünfhaus |       4 |                  5    |                 4.5  |              0.5  |         17.14 |               0.86 |
| 2 Leopoldstadt          |       4 |                  4.45 |                 3.25 |              1    |         22.75 |               0.72 |
| 7 Neubau                |       4 |                  4.05 |                 3    |              0.75 |         19.3  |               0.04 |
| 1 Innere Stadt          |       4 |                  5.7  |                 1.5  |              0.25 |         25.89 |              -0.13 |
| 19 Döbling              |       4 |                  4.45 |                 2.25 |              0.5  |         21.72 |              -0.32 |
| 10 Favoriten            |       4 |                  4.3  |                 2    |              0.5  |         14.19 |              -0.51 |
| 9 Alsergrund            |       4 |                  4.3  |                 2.5  |              0.25 |         19.28 |              -0.66 |

**Rudolfsheim-Fünfhaus (15th) tops the index** with the highest hipster score in the sample (4.5 of 6 signals per café on average), ahead of **Leopoldstadt (2nd)**, where all four cafés we picked are specialty cafés. **Alsergrund (9th) and Favoriten (10th) are at the bottom.** The biggest surprise, in our opinion, was **Neubau (7th)**, since it's Vienna's best-known hip district: it lands right in the middle (0.04) and has the cheapest median coffee in our sample (€4.05). We believe that one possible reason is that Neubau's cafés are already "settled" hip, with old bar-cafés next to the third-wave places, but with 4 cafés per district this could also be our selection.

Leopoldstadt's share of specialty cafés (100%) is partly by design: we deliberately included Praterstraße's well-known specialty coffee bars.

### 2. Expensive rent, hip coffee?
![Index vs rent](figures/03_index_vs_rent.png)

**The index barely follows rent: the correlation is r = 0.12** across the 7 districts. The coffee price alone follows rent more (r = 0.54), mostly because the most expensive district (1st, €25.89/m²) also has the most expensive coffee (€5.70).

The gap to the fitted line shows which districts' cafés are hipper or more traditional than their rent would suggest:

| district | rent €/m² | index | gap to the line |
|:--|--:|--:|--:|
| 15 Rudolfsheim-Fünfhaus | 17.14 | 0.86 | **+0.91** |
| 2 Leopoldstadt | 22.75 | 0.72 | +0.67 |
| 7 Neubau | 19.30 | 0.04 | +0.05 |
| 1 Innere Stadt | 25.89 | −0.13 | −0.24 |
| 19 Döbling | 21.72 | −0.32 | −0.35 |
| 10 Favoriten | 14.19 | −0.51 | −0.40 |
| 9 Alsergrund | 19.28 | −0.66 | −0.65 |

**The 15th and the 2nd are far above the line.** Their cafés look like those of a much more expensive district. The 1st and 19th are below it: expensive, but traditional.

### 3. What a cappuccino costs
![Coffee price by district](figures/01_coffee_price_by_district.png)

The median cappuccino/melange ranges from **€4.05 in Neubau to €5.70 in the Innere Stadt**. Rudolfsheim-Fünfhaus is the second most expensive district (€5.00), even though it has the second-lowest rent of our seven districts.

### 4. Kaffeehaus vs third wave
![Café types](figures/04_cafe_types.png)

The Innere Stadt and Alsergrund are the most traditional in our sample: only 1 of 4 cafés in each is a specialty café. Leopoldstadt (4 of 4) and Neubau (3 of 4) are the most third-wave.

### 5. The oat milk premium
![Oat milk premium](figures/05_oat_milk_premium.png)

Contrary to our expectation, 19 of our 28 cafés state an oat milk surcharge (including cafés where it is free), and the average is €0.39. The two districts at the top of the Flat White Index, Leopoldstadt and Rudolfsheim-Fünfhaus, charge the most (€0.60), while Döbling (€0.15), the Innere Stadt and Favoriten (€0.20 each) charge the least. So in our sample, hip districts do not treat oat milk as a free standard option. They charge a premium for it, and Alsergrund (€0.50) is the only exception to this pattern among the low-index districts.

### 6. How accurate was Bedrock at reading menus?

| field                 |   cafés |   corrected by hand |   accuracy |
|:----------------------|--------:|--------------------:|-----------:|
| cafe_type             |      28 |                   0 |      1     |
| espresso              |      28 |                   1 |      0.964 |
| cappuccino            |      28 |                   1 |      0.964 |
| melange               |      28 |                   0 |      1     |
| flat_white            |      28 |                   0 |      1     |
| latte                 |      28 |                   0 |      1     |
| oat_milk_surcharge    |      28 |                   0 |      1     |
| has_oat_milk          |      28 |                   0 |      1     |
| has_avocado_toast     |      28 |                   0 |      1     |
| has_matcha            |      28 |                   0 |      1     |
| has_filter_coffee     |      28 |                   0 |      1     |
| has_traditional_items |      28 |                   0 |      1     |
| **all fields**        |   **336** |                 **2** |  **0.994** |

**Nova Lite got 334 of 336 values right (99.4%).** We only had to fix one espresso price and one cappuccino price. Many menus were clean typed text (websites, speisekarte.de), which is the easy case, so the accuracy on messy photos of printed menus would probably be lower.

## Conclusion

The Flat White Index barely follows rent (r = 0.12 across our 7 districts), so in our sample café menus and rents do not move together. Rudolfsheim-Fünfhaus has the highest index of all seven districts, even though its average rent is €8.75/m² lower than in the Innere Stadt (€17.14 vs €25.89). Leopoldstadt is the other district far above the regression line. **Glaeser, Kim and Luca (2018) found that new cafés appear before house prices rise in US cities; if the same holds in Vienna, these two districts are the most likely to become more expensive next**. The Innere Stadt and Döbling are the opposite case: high rents, traditional cafés. Neubau, usually seen as Vienna's hip district, comes out average and has the cheapest coffee in our sample (€4.05). The oat milk surcharge follows the index too: Leopoldstadt and Rudolfsheim-Fünfhaus charge the most (€0.60), Döbling the least (€0.15).

On the method side, Nova Lite extracted 334 of 336 menu values correctly (99.4%), so it worked well for turning menus into data, at least for menus that were clean, typed text.

**Limitations of the analysis:** with 4 cafés per district, one café can move a district's median price or hipster score a lot. We collected the menus once, so we can't say whether a district is changing, only how it looks now. With 7 districts, the correlation describes our sample and is not a significance test, and nothing in it shows that cafés cause rents to rise or the other way round.

**How we would extend our project:** First, a bigger and random sample: OpenStreetMap lists every café in Vienna, so we could draw 10-15 cafés per district at random instead of picking them from guides, and cover all 23 districts. Second, repeat the collection every six months. The app already stores every menu with a date in S3, so a second round would show which districts are actually changing, and we could compare that with the rent tables immopreise.at publishes each month. That would let us test the real question, whether café menus change *before* rents do. Third, add more district data (average income, share of residents under 35, new business registrations) and use a regression instead of a single correlation. Finally, we would test the extraction on photos of printed menus taken in the cafés, since our 99.4% accuracy comes mostly from clean, typed menus.

## Costs

Estimated with the price table in the app (`PRICES` in [`streamlit_app.py`](streamlit_app.py)) and the app's call log, summed in section 12 of the notebook. It includes all our test runs and the first version of the app, which translated whole menus.

| Service | What we used | Calls | Estimated cost |
|---|---|---|---|
| Textract | 72 menu pages × $0.0015 per page | 72 | $0.108 |
| Comprehend | language detection + key phrases, $0.0001 per 100 characters | 67 | $0.168 |
| Translate | $15 per 1M characters; most of this is from the first version, which translated whole menus | 23 | $0.680 |
| Bedrock (Nova Lite) | $0.078 / $0.312 per 1M input / output tokens | 31 | $0.005 |
| S3 | PUT / LIST / GET requests (storage is a few MB) | 125 | $0.0006 |
| **Total** | | **318** | **$0.962** |

Translate (71%) and Comprehend (18%) made up almost all of the cost, because both charge per character of text. Bedrock, which did the actual extraction, cost only half a cent for 31 calls. Translating only the key phrases instead of whole menus was the most important cost decision of the project.
