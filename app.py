import os

from flask import Flask, render_template, request

from src import runstore, verifier
from src.page_fixer import PageRemediator

web_app = Flask(__name__, template_folder="templates")


@web_app.route("/", methods=["POST", "GET"])
def home():
    if request.method == "POST":
        target_url = request.form.get("target_url")
        outcome = PageRemediator().process_url(target_url)

        # Asset URLs were absolutised and identity stamps applied inside the
        # remediator, before the before-snapshot was taken -- so the two versions
        # differ only by the fixes themselves.
        fixed_html = str(outcome.soup)

        session_id = runstore.create_session_id()
        runstore.persist_session(
            session_id,
            outcome.html_before,
            fixed_html,
            {"url": outcome.url, "modified_ids": sorted(outcome.modified_ids)},
        )

        return render_template(
            "home.html",
            output=fixed_html,
            session_id=session_id,
            issues=outcome.issues,
        )

    return render_template("home.html")


@web_app.route("/verify", methods=["POST"])
def verify_fixes():
    """Compare the remediated HTML against the original page."""
    session_id = request.form.get("session_id", "")
    session_data = runstore.fetch_session(session_id)
    if session_data is None:
        return render_template(
            "home.html",
            error="That result has expired. Please run the scan again.",
        )

    initial_html, fixed_html, metadata = session_data
    summary = verifier.execute_verification(
        metadata.get("url", ""),
        initial_html,
        fixed_html,
        metadata.get("modified_ids", []),
    )

    return render_template(
        "home.html",
        output=fixed_html,
        session_id=session_id,
        report=summary.as_dict(),
    )


if __name__ == "__main__":
    # Werkzeug's debugger is an interactive console -- shipping it enabled
    # is remote code execution. Opt in locally with FLASK_DEBUG=1.
    debug_mode = os.environ.get("FLASK_DEBUG", "").lower() in ("1", "true", "yes")
    web_app.run(debug=debug_mode)