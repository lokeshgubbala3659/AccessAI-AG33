import requests
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from bs4 import BeautifulSoup
from urllib.parse import urljoin

from .ai_helper import generate_alt_text, generate_field_label
from .color_checker import fix_page_contrast

# Stamped on every element before any fixer runs, so the verifier can match
# old -> new. A selector path like `div:nth-child(3) > input` cannot be used:
# inserting a <label> shifts the nth-child index of every following sibling,
# so the fix would invalidate its own identity scheme.
CONCURRENT_LIMIT = 8

NODE_ID_ATTR = "data-aai-id"
INSERTED_NODE_ATTR = "data-aai-new"

RemediationOutcome = namedtuple(
    "RemediationOutcome", "url soup issues html_before modified_ids"
)


def assign_element_ids(doc_soup):
    """Give every element a stable identity before anything is modified."""
    for idx, el in enumerate(doc_soup.find_all(True)):
        el[NODE_ID_ATTR] = str(idx)


def flag_inserted_node(tag_el):
    """Flag a node the fixer inserted, so it isn't read as a mystery element."""
    tag_el[INSERTED_NODE_ATTR] = "1"
    return tag_el


def clean_element_ids(doc_soup):
    """Remove the stamps. Not used by the app -- the served HTML keeps them so
    what the user sees is byte-identical to what was verified -- but useful if
    a caller wants clean output."""
    for el in doc_soup.find_all(True):
        el.attrs.pop(NODE_ID_ATTR, None)
        el.attrs.pop(INSERTED_NODE_ATTR, None)


class PageRemediator:
    def __init__(self):
        self.target_url = ""
        self.raw_html = ""
        self.doc_soup = None

    def process_url(self, target_url):
        """Fetch, patch, and return both versions plus what changed.

        Order matters: URLs are absolutised and ids stamped *before*
        `html_before` is serialised, so the two versions differ only by the
        fixes themselves -- not by asset resolution or missing stamps.
        """
        audit_issues = []
        res = requests.get(target_url)
        self.doc_soup = BeautifulSoup(res.text, "html.parser")
        self.target_url = res.url  # post-redirect, so relative paths resolve correctly
        self.raw_html = res.text

        self.resolve_relative_assets()
        assign_element_ids(self.doc_soup)
        initial_html = str(self.doc_soup)

        audit_issues.extend(self.remediate_images())
        audit_issues.extend(self.remediate_form_labels())
        audit_issues.extend(self.remediate_contrast())

        touched_ids = set()
        for entry in audit_issues:
            touched_ids.update(entry.get("ids") or ())

        return RemediationOutcome(
            self.target_url, self.doc_soup, audit_issues, initial_html, touched_ids
        )

    def resolve_relative_assets(self):
        """Rewrite relative asset URLs to absolute.

        A `srcdoc` iframe inherits its base URL from the parent document, so
        without this every stylesheet, image and script would be requested
        from the app's own origin instead of the scraped site.
        """
        for tag_name, attr_name in (("a", "href"), ("img", "src"),
                                    ("link", "href"), ("script", "src")):
            for el in self.doc_soup.find_all(tag_name):
                if attr_name in el.attrs:
                    el[attr_name] = urljoin(self.target_url, el[attr_name])

    def remediate_images(self):
        """Generate alt text for images that have none.

        The API calls fan out; the soup is only ever mutated from this thread.
        BeautifulSoup is not thread-safe, so the shape is always: collect
        targets, run the network calls in parallel, then apply results in order.
        """
        img_queue = []
        for img_tag in self.doc_soup.find_all("img"):
            if img_tag.get("alt"):  # covers both missing and empty alt
                continue
            src_url = img_tag.get("src")
            if not src_url:
                continue
            if not src_url.startswith(("http://", "https://")):
                src_url = urljoin(self.target_url, src_url)  # relative -> absolute
            img_queue.append((img_tag, src_url))

        if not img_queue:
            return []

        with ThreadPoolExecutor(max_workers=min(CONCURRENT_LIMIT, len(img_queue))) as executor:
            generated_alts = list(executor.map(lambda item: generate_alt_text(item[1]), img_queue))

        img_issues = []
        for (img_tag, _), alt_desc in zip(img_queue, generated_alts):
            img_tag["alt"] = alt_desc
            img_issues.append({
                "type": "alt",
                "source": "image",
                "target": img_tag.get("src"),
                "old": "",
                "new": alt_desc,
                "ids": [img_tag.get(NODE_ID_ATTR)],
            })
        return img_issues

    def remediate_form_labels(self):
        """Add missing labels and replace ones that don't describe their input.

        An input that already has a label costs two calls (suitability check,
        then generation), so parallelising matters more here than for images.
        """
        input_queue = []
        for input_tag in self.doc_soup.find_all("input"):
            if not input_tag.get("id"):  # <label for> needs an id to point at
                continue
            input_queue.append((input_tag, self.doc_soup.find("label", attrs={"for": input_tag["id"]})))

        if not input_queue:
            return []

        with ThreadPoolExecutor(max_workers=min(CONCURRENT_LIMIT, len(input_queue))) as executor:
            proposed_labels = list(executor.map(lambda item: generate_field_label(item[0], item[1]), input_queue))

        label_issues = []
        for (input_tag, existing_lbl), new_lbl_text in zip(input_queue, proposed_labels):
            if new_lbl_text == "y":  # existing label already fits, or the call failed
                continue

            if existing_lbl is None:  # `not existing_lbl` is falsy for an EMPTY <label></label>
                created_lbl = self.doc_soup.new_tag("label")
                created_lbl["for"] = input_tag["id"]
                created_lbl.string = new_lbl_text
                input_tag.insert_before(flag_inserted_node(created_lbl))
                input_tag.insert_before(flag_inserted_node(self.doc_soup.new_tag("br")))
                label_issues.append({
                    "type": "label",
                    "source": "inserted",
                    "target": input_tag["id"],
                    "old": None,
                    "new": new_lbl_text,
                    "ids": [input_tag.get(NODE_ID_ATTR)],
                })
            else:
                prev_text = existing_lbl.get_text(strip=True)
                existing_lbl.string = new_lbl_text
                # Rewriting the text changes the label's width; recording the id
                # tells the verifier that was deliberate.
                label_issues.append({
                    "type": "label",
                    "source": "rewritten",
                    "target": input_tag["id"],
                    "old": prev_text,
                    "new": new_lbl_text,
                    "ids": [existing_lbl.get(NODE_ID_ATTR)],
                })

        return label_issues

    def remediate_contrast(self):
        return fix_page_contrast(self.target_url, self.doc_soup)


# Run as a module so the relative imports resolve:
#     python -m src.page_fixer http://localhost:8000/templates/experiment.html
if __name__ == "__main__":
    import sys
    sample_url = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000/experiment.html"
    outcome = PageRemediator().process_url(sample_url)
    print(f"{len(outcome.issues)} total fixes, {len(outcome.modified_ids)} elements touched")
    for log_item in outcome.issues:
        print("   ", log_item)