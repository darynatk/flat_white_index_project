"""The Flat White Index: what café menus say about gentrification in Vienna.

Upload a menu photo of a café -> Textract reads it -> Comprehend detects the language ->
Comprehend pulls key phrases -> Translate turns them into English -> Bedrock (Nova Lite) turns the
menu into clean JSON (prices, café type, hipster signals) -> we check the values by hand -> S3.
"""

import io
import json
import math
import os
import re
import time
import uuid
from datetime import datetime

import boto3
import pandas as pd
import streamlit as st
from botocore.exceptions import BotoCoreError, ClientError
from pypdf import PdfReader, PdfWriter

# ---------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------

# the 7 districts we compare. We picked pairs that should be far apart on gentrification:
# tourist centre (1), "up and coming" (2, 15), already hip (7), student/university area (9),
# working-class (10) and wealthy suburb (19). Ottakring (16) was our first idea, but the rent
# table we use (immopreise.at) has no average for it, so we took 15 instead.
DISTRICTS = [
    "1 Innere Stadt",
    "2 Leopoldstadt",
    "7 Neubau",
    "9 Alsergrund",
    "10 Favoriten",
    "15 Rudolfsheim-Fünfhaus",
    "19 Döbling",
]

# the only Bedrock models we are allowed to use are Nova Micro/Lite and Ministral 3B/8B.
# We use Nova Lite because menus are messy (two columns, sizes, "+0,50 Hafermilch") and
# Micro is the smallest model; Lite is still very cheap. "eu." = EU cross-region inference profile.
MODEL_ID = "eu.amazon.nova-lite-v1:0"

# languages that Comprehend's key phrase detection supports (from the Comprehend docs)
COMPREHEND_LANGUAGES = {"en", "es", "fr", "de", "it", "pt", "ar", "hi", "ja", "ko", "zh", "zh-TW"}

# at most this many pages per café. Textract is paid per page, and the coffee and food pages are all we need
MAX_PAGES = 10

# estimated prices in USD, from the AWS pricing pages (eu-west-1 / EU), checked Dec 2026
PRICES = {
    "s3_put": 0.005 / 1000,  # S3 Standard PUT and LIST: $0.005 per 1,000 requests
    "s3_list": 0.005 / 1000,
    "s3_get": 0.0004 / 1000,  # S3 Standard GET: $0.0004 per 1,000 requests
    "textract_page": 0.0015,  # DetectDocumentText: $0.0015 per page (first 1M pages)
    "comprehend_unit": 0.0001,  # $0.0001 per unit of 100 characters, minimum 3 units per request
    "translate_char": 15 / 1_000_000,  # $15 per 1M characters
    "nova_lite_input_token": 0.078 / 1_000_000,  # Nova Lite (EU): $0.078 per 1M input tokens
    "nova_lite_output_token": 0.312 / 1_000_000,  # and $0.312 per 1M output tokens
}

# the fields we ask Bedrock for. Prices are numbers (EUR), the rest are true/false or a category
PRICE_FIELDS = ["espresso", "cappuccino", "melange", "flat_white", "latte", "oat_milk_surcharge"]
BOOL_FIELDS = ["has_oat_milk", "has_avocado_toast", "has_matcha", "has_filter_coffee", "has_traditional_items"]
CAFE_TYPES = ["traditional_kaffeehaus", "specialty", "chain", "bakery", "other"]

SYSTEM_PROMPT = """You read the text of a café menu from Vienna (usually German, sometimes English).
Return ONLY one JSON object, no other text, with exactly these fields:
- "cafe_type": one of "traditional_kaffeehaus", "specialty", "chain", "bakery", "other".
  traditional_kaffeehaus = classic Viennese coffee house (Melange, Einspänner, Verlängerter, Sachertorte, Apfelstrudel, Gulasch, Schnitzel).
  specialty = third-wave coffee bar (flat white, filter or V60, single origin, own roastery, oat milk, avocado toast, matcha, bowls).
  chain = a chain such as Starbucks, Coffeeshop Company, Aida, Der Mann, Anker, Ströck, Felber, McCafé, Tchibo.
  bakery = a bakery that also sells coffee.
- "espresso", "cappuccino", "melange", "flat_white", "latte": price in EUR of the regular size as a number, or null if the drink is not on the menu.
- "oat_milk_surcharge": extra price in EUR for oat or other plant milk as a number, 0 if plant milk is free, null if the menu does not say.
- "has_oat_milk", "has_avocado_toast", "has_matcha", "has_filter_coffee", "has_traditional_items": true or false.
Rules: use a dot as decimal separator. If a drink comes in several sizes, take the smallest. Never invent a price that is not in the text."""


# ---------------------------------------------------------------------------------------------
# "Under the hood": every AWS call gets logged here
# ---------------------------------------------------------------------------------------------

def get_log():
    """The list of logged AWS calls. It lives in session_state so it survives reruns (every click is a rerun)."""
    if "aws_log" not in st.session_state:
        st.session_state.aws_log = []  # start empty once per browser session
    return st.session_state.aws_log


def comprehend_cost(text):
    """Comprehend charges per 100 characters, with a minimum of 3 units (300 characters) per request."""
    units = max(3, math.ceil(len(text) / 100))  # round up to the next 100 characters, at least 3
    return units * PRICES["comprehend_unit"]


@st.cache_resource
def get_clients():
    """One boto3 client per service. boto3 reads the keys and the region from the environment variables."""
    return {
        "s3": boto3.client("s3"),
        "textract": boto3.client("textract"),
        "comprehend": boto3.client("comprehend"),
        "translate": boto3.client("translate"),
        "bedrock-runtime": boto3.client("bedrock-runtime"),
    }


def call_aws(service, operation, cost, **kwargs):
    """Call one AWS operation, time it and log service, operation, request ID, latency and cost.

    cost is either a number, or a function that gets the response and returns a number
    (for Bedrock we only know the cost after the call, from the token counts in the response).
    Errors are not caught here on purpose: the caller catches them and shows them on the screen.
    """
    client = get_clients()[service]  # pick the right client, e.g. "textract"
    start = time.perf_counter()  # start the stopwatch
    response = getattr(client, operation)(**kwargs)  # same as client.detect_document_text(**kwargs), etc.
    latency_ms = (time.perf_counter() - start) * 1000  # stop the stopwatch, in milliseconds
    est_cost = cost(response) if callable(cost) else cost  # Bedrock: from tokens; everything else: fixed
    get_log().append({
        "Time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "Service": service,
        "Operation": operation,
        "Request ID": response["ResponseMetadata"]["RequestId"],  # every AWS response has one
        "Latency (ms)": round(latency_ms),
        "Est. cost ($)": est_cost,
    })
    return response


def show_aws_error(e, what):
    """Show an AWS error as a red box with its error code, instead of a stack trace."""
    if isinstance(e, ClientError):  # AWS answered, but said no (wrong key, no access, bad input...)
        code = e.response["Error"]["Code"]  # e.g. "SignatureDoesNotMatch", "UnsupportedDocumentException"
        message = e.response["Error"]["Message"]
        st.error(f"Could not {what}. AWS error code: **{code}**. {message}")
    else:  # BotoCoreError: something broke before AWS answered (network, missing credentials...)
        st.error(f"Could not {what}. Connection problem: {e}")


def show_under_the_hood():
    """The panel with every AWS call of this session, plus the total estimated cost."""
    log = get_log()
    with st.expander(f"🔧 Under the hood ({len(log)} AWS calls this session)"):
        if not log:
            st.caption("No AWS calls yet.")
            return
        df = pd.DataFrame(log)
        st.dataframe(df, hide_index=True, column_config={
            "Est. cost ($)": st.column_config.NumberColumn(format="$%.6f")})  # costs are tiny, so 6 decimals
        st.caption(f"Estimated cost of this session: ${df['Est. cost ($)'].sum():.4f}")
        st.download_button("⬇️ Download log as CSV", df.to_csv(index=False), "aws_log.csv", "text/csv")


# ---------------------------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------------------------

def cut_bytes(text, max_bytes):
    """Cut a text to at most max_bytes in UTF-8 (AWS limits are in bytes, and ä/ö/ü/€ take 2-3 bytes)."""
    return text.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")  # "ignore" drops a half-cut letter


def slugify(name):
    """'Café Sperl' -> 'cafe-sperl', so the name can be part of an S3 key."""
    name = name.lower().replace("é", "e").replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return re.sub(r"[^a-z0-9]+", "-", name).strip("-")  # everything that's not a letter or digit becomes "-"


def district_number(district):
    """'7 Neubau' -> '07', so the files sort nicely by district in S3."""
    return district.split()[0].zfill(2)


def to_plain(value):
    """Turn pandas/numpy values into plain Python (NaN -> None), so json.dumps can save them."""
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):  # empty number cell in the editor
        return None
    if hasattr(value, "item"):  # numpy.float64, numpy.bool_ ... -> float, bool
        value = value.item()
        if isinstance(value, float) and math.isnan(value):
            return None
    return value


def parse_json(text):
    """Get the JSON object out of the model's answer (sometimes it wraps it in ```json ... ```)."""
    start, end = text.find("{"), text.rfind("}")  # first "{" and last "}"
    if start == -1 or end == -1:
        raise ValueError(f"No JSON object in the model's answer: {text[:200]}")
    return json.loads(text[start:end + 1])


def normalize_extracted(raw):
    """Keep only the fields we asked for, with the right types, so every café has the same columns."""
    out = {"cafe_type": raw.get("cafe_type") if raw.get("cafe_type") in CAFE_TYPES else "other"}
    for field in PRICE_FIELDS:
        value = raw.get(field)
        try:
            out[field] = None if value is None else round(float(str(value).replace(",", ".")), 2)  # "4,20" -> 4.2
        except ValueError:
            out[field] = None  # the model wrote something that is not a number, e.g. "n/a"
    for field in BOOL_FIELDS:
        out[field] = bool(raw.get(field, False))  # missing -> False
    return out


# ---------------------------------------------------------------------------------------------
# The pipeline: one menu -> structured data
# ---------------------------------------------------------------------------------------------

def menu_pages(files):
    """Turn the uploaded files into a list of single pages: (bytes, extension, label).

    A screenshot is one page. A PDF gets split into its pages with pypdf, because Textract's quick
    (synchronous) call only reads 1-page PDFs. The alternative, Textract's async job for multi-page PDFs,
    needs the file in S3 and a loop that waits for the job, which is a lot more code for the same text.
    """
    pages = []
    for name, data in files:
        extension = name.rsplit(".", 1)[-1].lower()  # "png", "jpg", "jpeg" or "pdf"
        if extension == "pdf":
            reader = PdfReader(io.BytesIO(data))  # read the PDF from memory
            for i, page in enumerate(reader.pages, start=1):
                writer = PdfWriter()  # a new PDF with just this one page
                writer.add_page(page)
                buffer = io.BytesIO()
                writer.write(buffer)
                pages.append((buffer.getvalue(), "pdf", f"{name} p.{i}"))
        else:
            pages.append((data, extension, name))
    return pages


def chunks(text, max_bytes):
    """Split a long text into pieces of at most max_bytes, at line breaks, so no line is cut in half."""
    pieces, current = [], ""
    for line in text.split("\n"):
        if current and len((current + "\n" + line).encode("utf-8")) > max_bytes:  # this line wouldn't fit anymore
            pieces.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        pieces.append(cut_bytes(current, max_bytes))  # cut_bytes only matters if one single line is huge
    return pieces


def analyze_menu(files, cafe_name, district, bucket):
    """Run the whole AWS pipeline for one café (one or more menu pages) and return everything we found.

    files is a list of (file name, bytes): screenshots and/or PDFs, all from the same café.
    """
    pages = menu_pages(files)
    if len(pages) > MAX_PAGES:  # protects the budget: Textract is the most expensive step, per page
        raise ValueError(f"That's {len(pages)} pages. Upload at most {MAX_PAGES} (the drinks and food pages are enough).")

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = f"raw/menus/{district_number(district)}_{slugify(cafe_name)}_{stamp}"
    raw_keys, page_texts, empty_pages = [], [], []

    for n, (data, extension, label) in enumerate(pages, start=1):
        # 1. S3: keep every original page, so we can always go back to it (the "raw" layer of our data lake)
        raw_key = f"{base}_p{n}.{extension}"
        call_aws("s3", "put_object", PRICES["s3_put"], Bucket=bucket, Key=raw_key, Body=data)
        raw_keys.append(raw_key)

        # 2. Textract: read the text of this page. We send the bytes directly (max 10 MB per page).
        #    We use Textract instead of letting Nova Lite read the image, so the OCR step is separate and
        #    we can see exactly what text the model got.
        textract = call_aws("textract", "detect_document_text", PRICES["textract_page"], Document={"Bytes": data})
        lines = [b["Text"] for b in textract["Blocks"] if b["BlockType"] == "LINE"]  # one entry per line of the menu
        if lines:
            page_texts.append(f"--- page {n} ---\n" + "\n".join(lines))  # page markers help Bedrock and us
        else:
            empty_pages.append(label)  # e.g. a blank page, or a page that's only a photo

    menu_text = "\n".join(page_texts)  # all pages of the café as one text
    if not menu_text.strip():
        raise ValueError(f"Textract found no text on: {', '.join(empty_pages)}. "
                         "Is the page blank? Try a sharper screenshot.")

    # 3. Comprehend: which language is the menu in? An English-only menu in Vienna is a hipster signal.
    #    We only send the first 4,900 bytes, because some Comprehend operations take at most 5,000 bytes,
    #    and the first page is enough to tell the language.
    lang_text = cut_bytes(menu_text, 4900)
    lang = call_aws("comprehend", "detect_dominant_language", comprehend_cost(lang_text), Text=lang_text)
    top_language = lang["Languages"][0]  # the languages come sorted by score, so [0] is the most likely
    language = top_language["LanguageCode"]  # e.g. "de" or "en"

    # 4. Comprehend: key phrases in the menu's OWN language ("Hafermilch", "Apfelstrudel", "single origin"...).
    #    Comprehend reads German directly, so we don't translate the whole menu first. We did that at first,
    #    but Translate costs $15 per 1M characters, and a 4-page menu cost ~$0.10 per café, which is
    #    ~$3 for 28 cafés (our whole group budget is $5). Languages Comprehend can't do fall back to English.
    #    At most 2 pieces of 4,900 bytes: the drinks and food pages are at the start, and it keeps the cost down.
    phrase_language = language if language in COMPREHEND_LANGUAGES else "en"
    key_phrases = set()  # a set, so the same phrase on two pages only counts once
    for piece in chunks(menu_text, 4900)[:2]:
        phrases = call_aws("comprehend", "detect_key_phrases", comprehend_cost(piece),
                           Text=piece, LanguageCode=phrase_language)
        key_phrases |= {p["Text"].lower() for p in phrases["KeyPhrases"]}
    key_phrases = sorted(key_phrases)[:150]  # 150 phrases is plenty, and it caps the Translate cost below

    # 5. Translate: only the short list of key phrases -> English (a few hundred characters instead of the
    #    whole menu), so the phrases are comparable across cafés in the notebook. English menus skip this step.
    if language != "en" and key_phrases:
        phrase_list = cut_bytes("\n".join(key_phrases), 9000)  # one phrase per line; TranslateText takes 10,000 bytes
        translated = call_aws("translate", "translate_text", len(phrase_list) * PRICES["translate_char"],
                              Text=phrase_list, SourceLanguageCode=language, TargetLanguageCode="en")
        key_phrases_en = sorted({p.strip().lower() for p in translated["TranslatedText"].split("\n") if p.strip()})
    else:
        key_phrases_en = key_phrases
    english_text = "\n".join(key_phrases_en)  # shown in the app, so we can see what Translate made of it

    # 6. Bedrock: turn the messy menu into clean JSON. temperature=0, because we want the same answer
    #    every time, not creativity. We send the original (German) text, so prices stay next to the right drink.
    def bedrock_cost(response):  # Bedrock is priced per token, and the response tells us how many we used
        usage = response["usage"]
        return (usage["inputTokens"] * PRICES["nova_lite_input_token"]
                + usage["outputTokens"] * PRICES["nova_lite_output_token"])

    answer = call_aws("bedrock-runtime", "converse", bedrock_cost,
                      modelId=MODEL_ID,
                      system=[{"text": SYSTEM_PROMPT}],
                      messages=[{"role": "user", "content": [{"text": f"Café name: {cafe_name}\n\nMenu text:\n{menu_text}"}]}],
                      inferenceConfig={"temperature": 0, "maxTokens": 600})
    answer_text = answer["output"]["message"]["content"][0]["text"]
    extracted = normalize_extracted(parse_json(answer_text))

    return {
        "cafe_name": cafe_name,
        "district": district,
        "source_files": [name for name, _ in files],
        "pages": len(pages),
        "empty_pages": empty_pages,
        "s3_raw_keys": raw_keys,
        "menu_language": language,
        "language_score": round(top_language["Score"], 3),
        "menu_text": menu_text,
        "english_text": english_text,
        "key_phrases": key_phrases_en,  # in English, so the notebook can compare cafés
        "key_phrases_original": key_phrases,  # in the menu's own language
        "model_id": MODEL_ID,
        "extracted": extracted,  # what Bedrock said, never changed afterwards
    }


def save_log_to_s3(bucket):
    """Save this session's AWS log as a CSV in S3 (one file per session, overwritten each time).

    The notebook reads all of these files for the ## Costs section and to count our calls.
    """
    df = pd.DataFrame(get_log())
    key = f"logs/{st.session_state.session_id}.csv"
    call_aws("s3", "put_object", PRICES["s3_put"], Bucket=bucket, Key=key, Body=df.to_csv(index=False).encode("utf-8"))


def save_cafe(result, final, bucket):
    """Save one café as JSON in S3: what Bedrock extracted AND what we corrected it to."""
    record = {k: v for k, v in result.items() if k not in ("menu_text", "english_text")}  # texts stay out, they're long
    record["final"] = final  # the hand-checked values: these are what we analyse
    record["saved_at"] = datetime.now().isoformat(timespec="seconds")
    record["menu_text"] = result["menu_text"]  # keep the OCR text at the end, for checking later
    key = f"processed/cafes/{district_number(result['district'])}_{slugify(result['cafe_name'])}.json"
    body = json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8")  # ensure_ascii=False keeps ä, ö, ü
    call_aws("s3", "put_object", PRICES["s3_put"], Bucket=bucket, Key=key, Body=body)
    return key


def load_all_cafes(bucket):
    """Read every saved café back from S3 into one table (one row per café)."""
    listing = call_aws("s3", "list_objects_v2", PRICES["s3_list"], Bucket=bucket, Prefix="processed/cafes/")
    rows = []
    for obj in listing.get("Contents", []):  # no "Contents" key at all if nothing is saved yet
        data = call_aws("s3", "get_object", PRICES["s3_get"], Bucket=bucket, Key=obj["Key"])
        record = json.loads(data["Body"].read())
        rows.append({"cafe_name": record["cafe_name"], "district": record["district"],
                     "menu_language": record["menu_language"], **record["final"]})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------------------------
# The two tabs
# ---------------------------------------------------------------------------------------------

def add_cafe_tab(bucket):
    """Tab 1: upload a menu, run the pipeline, check the values, save."""
    st.markdown("Upload a menu (photo, screenshot or 1-page PDF). The app reads it and fills in the table. "
                "**Check every value against the menu before you save**, this is our accuracy check.")

    col1, col2 = st.columns(2)
    cafe_name = col1.text_input("Café name", placeholder="e.g. Café Sperl")
    district = col2.selectbox("District", DISTRICTS)
    # several files at once: all screenshots (and/or PDFs) of ONE café. They are read as one menu.
    uploaded = st.file_uploader("Menu pages (all screenshots of this café at once, or a PDF)",
                                type=["png", "jpg", "jpeg", "pdf"], accept_multiple_files=True)

    if st.button("🔍 Analyze menu", type="primary", disabled=not (uploaded and cafe_name.strip())):
        try:
            with st.spinner(f"{len(uploaded)} file(s): Textract → Comprehend → Comprehend → Translate → Bedrock ..."):
                files = [(f.name, f.getvalue()) for f in uploaded]
                st.session_state.current = analyze_menu(files, cafe_name.strip(), district, bucket)
                # keep the images (not the PDFs) to show them next to the table while we check the values
                st.session_state.current_images = [data for name, data in files if not name.lower().endswith(".pdf")]
        except (ClientError, BotoCoreError) as e:
            show_aws_error(e, "analyze the menu")
        except (ValueError, json.JSONDecodeError) as e:  # empty OCR, or the model's answer was not JSON
            st.error(f"Could not read the menu: {e}")

    result = st.session_state.get("current")
    if not result:
        return

    st.divider()
    st.subheader(f"{result['cafe_name']} ({result['district']})")
    st.caption(f"{result['pages']} page(s) · menu language: **{result['menu_language']}** "
               f"(score {result['language_score']}) · model: {result['model_id']}")
    if result["empty_pages"]:  # e.g. a blank PDF page; the other pages were still read
        st.warning(f"No text found on: {', '.join(result['empty_pages'])}. The other pages were used.")

    left, right = st.columns([1, 2])
    with left:
        for i, image in enumerate(st.session_state.get("current_images") or [], start=1):
            st.image(image, caption=f"Page {i}")  # all screenshots, so we can check the table against them
        with st.expander("Text that Textract read"):
            st.text(result["menu_text"])
        with st.expander(f"Key phrases (Comprehend): {len(result['key_phrases_original'])}"):
            st.write(", ".join(result["key_phrases_original"]))
        with st.expander("Key phrases in English (Translate)"):
            st.write(", ".join(result["key_phrases"]))

    with right:
        st.markdown("**What Bedrock extracted. Fix anything that is wrong, then save.**")
        # one row, one column per field. The data_editor lets us correct values by clicking on them.
        df = pd.DataFrame([result["extracted"]])
        df[PRICE_FIELDS] = df[PRICE_FIELDS].astype(float)  # empty prices become NaN, so the cells stay number cells
        edited = st.data_editor(
            df, hide_index=True, num_rows="fixed",
            key=f"editor_{result['s3_raw_keys'][0]}",  # a new key per menu, so old edits don't carry over
            column_config={
                "cafe_type": st.column_config.SelectboxColumn("cafe_type", options=CAFE_TYPES, required=True),
                **{f: st.column_config.NumberColumn(f, format="€%.2f", min_value=0.0) for f in PRICE_FIELDS},
            },
        )
        if st.button("💾 Save café to S3", type="primary"):
            final = {k: to_plain(v) for k, v in edited.iloc[0].to_dict().items()}  # numpy/NaN -> plain Python
            try:
                key = save_cafe(result, final, bucket)
                save_log_to_s3(bucket)  # keep the log in S3 too, for the Costs section
                st.success(f"Saved to s3://{bucket}/{key}")
                st.session_state.current = None  # clear the form for the next café
                st.session_state.current_images = None
            except (ClientError, BotoCoreError) as e:
                show_aws_error(e, "save the café")


def results_tab(bucket):
    """Tab 2: everything saved so far, with a few quick charts (the real analysis is in the notebook)."""
    if st.button("🔄 Load all cafés from S3"):
        try:
            st.session_state.results = load_all_cafes(bucket)
        except (ClientError, BotoCoreError) as e:
            show_aws_error(e, "load the cafés")

    df = st.session_state.get("results")
    if df is None:
        st.info("Click the button to load the saved cafés.")
        return
    if df.empty:
        st.info("No cafés saved yet.")
        return

    # one coffee price per café: cappuccino, and if the café has none, melange (they are the same idea
    # in Vienna: espresso with milk foam). Without this, traditional cafés would drop out of the price chart.
    df["coffee_price"] = df["cappuccino"].fillna(df["melange"])

    c1, c2, c3 = st.columns(3)
    c1.metric("Cafés", len(df))
    c2.metric("Districts", df["district"].nunique())
    c3.metric("Median cappuccino/melange", f"€{df['coffee_price'].median():.2f}")

    st.subheader("Median cappuccino / melange price by district")
    st.bar_chart(df.groupby("district")["coffee_price"].median())

    st.subheader("Café types by district")
    st.bar_chart(pd.crosstab(df["district"], df["cafe_type"]))  # stacked bars: count of each café type

    st.subheader("All cafés")
    st.dataframe(df, hide_index=True)
    st.download_button("⬇️ Download as CSV", df.to_csv(index=False), "cafes.csv", "text/csv")


# ---------------------------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------------------------

def main():
    st.set_page_config(page_title="The Flat White Index", page_icon="☕", layout="wide")
    st.title("☕ The Flat White Index")
    st.caption("What café menus say about gentrification in Vienna")

    # stop with an error if an environment variable is missing
    required = ["APP_USERNAME", "APP_PASSWORD", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
                "AWS_DEFAULT_REGION", "S3_BUCKET"]
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        st.error(f"Missing environment variables: {', '.join(missing)}")
        st.stop()

    # log in with the username and password from the environment variables; nothing below runs before this
    username = st.text_input("Username")
    password = st.text_input("Password", type="password")
    if username != os.environ["APP_USERNAME"] or password != os.environ["APP_PASSWORD"]:
        st.stop()

    bucket = os.environ["S3_BUCKET"]  # the bucket name is a setting too, so it's not hard-coded
    # names this session's log file. The random part is there because we both use the app at the same time,
    # and two sessions started in the same second would otherwise overwrite each other's log
    st.session_state.setdefault("session_id", f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}")

    # sidebar: how many calls per service so far, so we can see when we reach 5+ per service
    with st.sidebar:
        st.header("This session")
        log = pd.DataFrame(get_log())
        if log.empty:
            st.caption("No AWS calls yet.")
        else:
            st.dataframe(log.groupby("Service").size().rename("calls"))
            st.metric("Estimated cost", f"${log['Est. cost ($)'].sum():.4f}")
            if st.button("💾 Save log to S3"):  # click before closing the tab, so no calls get lost
                try:
                    save_log_to_s3(bucket)
                    st.success("Log saved.")
                except (ClientError, BotoCoreError) as e:
                    show_aws_error(e, "save the log")

    tab_add, tab_results = st.tabs(["📸 Add a café", "📊 Results"])
    with tab_add:
        add_cafe_tab(bucket)
    with tab_results:
        results_tab(bucket)

    show_under_the_hood()  # at the very bottom, after all calls of this run


# Streamlit runs this file as "__main__". We put the page in main() so the test script can import
# the helper functions without drawing the page.
if __name__ == "__main__":
    main()
