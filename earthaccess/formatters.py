import html
import json
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import importlib_resources

STATIC_FILES = ["iso_bootstrap4.0.0min.css", "styles.css"]


def _load_static_files() -> list[str]:
    """Load styles."""
    return [
        importlib_resources.files("earthaccess.css").joinpath(fname).read_text("utf8")
        for fname in STATIC_FILES
    ]


def _repr_collection_html(collection: Any) -> str:
    """Render a collection summary for rich notebook display."""
    css_styles = _load_static_files()
    css_inline = f"""<div id="{uuid4()}" style="height: 0px; display: none">
            {"".join([f"<style>{style}</style>" for style in css_styles])}
            </div>"""

    summary = collection.summary
    title = summary.get("title") or summary.get("short-name") or "Untitled collection"
    doi = summary.get("doi")
    doi_html = html.escape(str(doi)) if doi else ""

    if doi:
        doi_identifier = str(doi).removeprefix("doi:")
        if doi_identifier.startswith("https://doi.org/"):
            doi_identifier = doi_identifier.removeprefix("https://doi.org/")
        if doi_identifier.startswith("10."):
            doi_url = f"https://doi.org/{quote(doi_identifier, safe='/')}"
            doi_html = (
                f'<a href="{html.escape(doi_url, quote=True)}" '
                f'target="_blank" rel="noopener noreferrer">{html.escape(str(doi))}</a>'
            )

    rows = [
        ("Short name", summary.get("short-name")),
        ("Concept ID", summary.get("concept-id")),
        ("Version", summary.get("version")),
        ("Granules", collection.get("meta", {}).get("granule-count")),
        ("File type", summary.get("file-type")),
        ("Data links", summary.get("get-data")),
        ("Cloud info", summary.get("cloud-info")),
        ("DOI / landing page", doi_html),
    ]
    table_rows = []
    for label, value in rows:
        if value is None or value == "" or value == [] or value == {}:
            continue
        rendered_value = (
            value
            if label == "DOI / landing page"
            else html.escape(
                json.dumps(value, ensure_ascii=False)
                if isinstance(value, (dict, list))
                else str(value)
            )
        )
        table_rows.append(
            "<tr>"
            f"<th scope=\"row\">{html.escape(label)}</th>"
            f"<td>{rendered_value}</td>"
            "</tr>"
        )

    metadata = html.escape(
        json.dumps(dict(collection), ensure_ascii=False, indent=2)
    )
    return f'''
    {css_inline}
    <div class="bootstrap">
      <div class="container-fluid border">
        <h3>{html.escape(str(title))}</h3>
        <table class="table table-sm">
          <tbody>
            {"".join(table_rows)}
          </tbody>
        </table>
        <details>
          <summary>Full collection metadata</summary>
          <pre><code>{metadata}</code></pre>
        </details>
      </div>
    </div>
    '''


def _repr_granule_html(granule: Any) -> str:
    css_styles = _load_static_files()
    css_inline = f"""<div id="{uuid4()}" style="height: 0px; display: none">
            {"".join([f"<style>{style}</style>" for style in css_styles])}
            </div>"""
    style = "max-height: 120px;"
    dataviz_img = "".join(
        [
            f'<a href="{link}"><img style="{style}" src="{link}" alt="Data Preview"/></a>'
            for link in granule.dataviz_links[:2]
            if link.startswith("http")
        ],
    )
    data_links = "".join(
        [
            f'<a href="{link}" target="_blank" class="btn btn-secondary btn-sm">{link.split("/")[-1]}</a>'
            for link in granule.data_links()
        ],
    )
    granule_size = round(granule._size, 2)  # noqa: SLF001

    # TODO: probably this needs to be integrated on a list data structure
    return f"""
    {css_inline}
    <div class="bootstrap">
      <div class="container-fluid border">
        <div class="row border">
          <div class="col-6">
            <p><b>Data</b>: {data_links}<p/>
            <p><b>Size</b>: {granule_size} MB</p>
            <p><b>Cloud Hosted</b>: <span>{granule.cloud_hosted}</span></p>
          </div>
          <div class="col-2 offset-sm-3 pull-right">
            {dataviz_img}
          </div>
        </div>
      </div>
    </div>
    """
