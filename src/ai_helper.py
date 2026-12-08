import io
import os
import requests
import PIL.Image
import google.generativeai as genai
from dotenv import load_dotenv

from . import BASE_DIR

# The key file lives at the project root, beside app.py -- resolve it
# absolutely so the working directory does not matter.
load_dotenv(os.path.join(BASE_DIR, "googleapikey.env"))
genai.configure(api_key=os.getenv("GEMAPI"))
gemini_client = genai.GenerativeModel("gemini-1.5-flash")


def generate_alt_text(image_url):
    try:
        res = requests.get(image_url)
        img_obj = PIL.Image.open(io.BytesIO(res.content))

        res = gemini_client.generate_content(
            ["Give alt for this image in less than five words in square brackets", img_obj]
        )

        return res.text.split("[")[1].split("]")[0]

    except Exception:
        return "Image description not available"


def check_label_suitability(current_label, input_el):
    res = gemini_client.generate_content(
        f"give answers in square brackets, Give True if current label is a suitable label to the input field else give False, Label: {current_label}; input: {input_el}; "
    )
    return res.text.split("[")[1].split("]")[0] == "True"


def generate_field_label(input_el, existing_label=""):
    try:
        if existing_label and check_label_suitability(existing_label, input_el):
            return "y"

        query = f"give answer in square brackets generate a one or two word label for the input field: {input_el}"
        res = gemini_client.generate_content(query)
        return res.text.split("[")[1].split("]")[0]

    except Exception as err:
        print(f"generate_field_label failed: {err}")
        # 'y' means "leave this input alone". Returning "" would blank an
        # existing good label -- an API hiccup would actively make the page
        # worse.
        return "y"


def update_inline_colors(inline_style):
    try:
        query = f"Given the inline style of an element in HTML, give a modified style with text color for the element based on background color, give answer inside square brackets: {inline_style}"
        res = gemini_client.generate_content(query)

        return res.text.split("[")[1].split("]")[0]

    except Exception as err:
        print(err)
        return inline_style  # never wipe the element's styling on failure


def propose_accessible_color(fg_hex, bg_hex):
    """Suggest an accessible text colour for `fg_hex` sitting on `bg_hex`.

    Returns a single hex colour so only the `color` property has to be
    touched -- asking for a whole style string back risks the model quietly
    dropping padding, font-size and everything else. Returns None on any
    failure so the caller can fall back to a deterministic pick; the answer
    is verified against the WCAG threshold by the caller either way.
    """
    try:
        query = (
            "Pick an accessible text colour for a web page. "
            f"The background colour is {bg_hex} and the current text colour is {fg_hex}. "
            "The replacement must keep the original hue as far as possible and must "
            "reach a WCAG contrast ratio of at least 4.5:1 against that background. "
            "Answer with only a hex colour inside square brackets, like [#1a1a1a]."
        )
        res = gemini_client.generate_content(query)
        return res.text.split("[")[1].split("]")[0].strip()

    except Exception as err:
        print(f"propose_accessible_color failed: {err}")
        return None