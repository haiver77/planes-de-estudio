#!/usr/bin/env python3
"""Descarga los transcripts de The Big Bang Theory (bigbangtrans.wordpress.com)
y los guarda como Markdown en resources/en/big_bang_theory/transcript/.

Entrada : resources/en/big_bang_theory/big_bang_theory_transcripts_links.csv (Title,Link)
Salida  : transcript/sXXeYY-nombre.md  (ej. s01e01-pilot.md)
Log     : transcript/_errors.log (se reescribe en cada ejecucion)

Reglas:
  - Serie y episodio salen del titulo del CSV, no de la URL.
  - Se confia siempre en el enlace del CSV (sin validar titulo ni probar variantes).
  - Re-ejecutable: omite archivos existentes. 3 intentos con backoff y ~1 s entre peticiones.

Uso:
  python scripts/download_big_bang_transcripts.py --dry-run
  python scripts/download_big_bang_transcripts.py --only s01e01
  python scripts/download_big_bang_transcripts.py --series 1
  python scripts/download_big_bang_transcripts.py            # todo

Requiere: requests, beautifulsoup4
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import requests
from bs4 import BeautifulSoup, Tag

REPO_ROOT = Path(__file__).resolve().parent.parent
BBT_DIR = REPO_ROOT / "resources" / "en" / "big_bang_theory"
DEFAULT_CSV = BBT_DIR / "big_bang_theory_transcripts_links.csv"
DEFAULT_OUT = BBT_DIR / "transcript"

USER_AGENT = "Mozilla/5.0 (compatible; transcript-downloader; personal study use)"
MAX_ATTEMPTS = 3
PAUSE_SECONDS = 1.0
MIN_BODY_CHARS = 500  # menos que esto se considera contenido vacio/incompleto

TITLE_RE = re.compile(r"^Series\s+(\d+)\s+Episode\s+(\d+)\s*[\u2013\u2014-]\s*(.+?)\s*$")
SPEAKER_RE = re.compile(r"^([^:()\n]{1,40}?)(?:\s*\(([^)]*)\))?\s*:\s*(.*)$")
PAREN_RE = re.compile(r"\(([^()]*)\)")


@dataclass
class Episode:
    series: int
    episode: int
    name: str
    url: str

    @property
    def code(self) -> str:
        return f"s{self.series:02d}e{self.episode:02d}"

    @property
    def filename(self) -> str:
        return f"{self.code}-{slugify(self.name)}.md"


# --------------------------------------------------------------------------
# CSV y nombres
# --------------------------------------------------------------------------

def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()


def parse_title(title: str) -> tuple[int, int, str] | None:
    m = TITLE_RE.match(clean_text(title))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), m.group(3)


def slugify(name: str) -> str:
    name = clean_text(name)
    if name.lower() == "pilot episode":
        return "pilot"
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    name = re.sub(r"^the\s+", "", name, flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def read_episodes(csv_path: Path) -> tuple[list[Episode], list[str]]:
    episodes: list[Episode] = []
    problems: list[str] = []
    with csv_path.open(encoding="utf-8-sig", newline="") as fh:
        for line_no, row in enumerate(csv.DictReader(fh), start=2):
            title, link = (row.get("Title") or "").strip(), (row.get("Link") or "").strip()
            parsed = parse_title(title)
            if not parsed or not link:
                problems.append(f"CSV linea {line_no}: fila no valida: {title!r} / {link!r}")
                continue
            episodes.append(Episode(*parsed, url=link))
    return episodes, problems


# --------------------------------------------------------------------------
# HTML -> Markdown
# --------------------------------------------------------------------------

def _lines_of(p: Tag) -> list[str]:
    for br in p.find_all("br"):
        br.replace_with("\n")
    return [clean_text(line) for line in p.get_text().split("\n") if clean_text(line)]


def _italicize_parens(text: str) -> str:
    return PAREN_RE.sub(lambda m: f"*({m.group(1).strip()})*", text)


def _format_line(line: str) -> tuple[str, str]:
    """Devuelve (tipo, markdown). tipo: scene | writer | dialogue | direction | text."""
    if re.match(r"^Written by\b", line, re.IGNORECASE):
        return "writer", f"*{line}*"

    scene = re.match(r"^Scene\s*:\s*(.*)$", line, re.IGNORECASE)
    if scene:
        return "scene", f"## Scene: {scene.group(1).strip()}"

    if line.startswith("(") and line.rstrip(".").endswith(")"):
        # el sitio suele anadir un "." tras el parentesis de cierre: "(...)."
        if line.endswith(").") and not line.endswith("))."):
            line = line[:-1]
        return "direction", f"*{line}*"

    m = SPEAKER_RE.match(line)
    if m and len(m.group(1).split()) <= 5:
        speaker, note, speech = m.group(1).strip(), m.group(2), m.group(3).strip()
        parts = [f"**{speaker}:**"]
        if note:
            parts.append(f"*({note.strip()})*")
        if speech:
            parts.append(_italicize_parens(speech))
        return "dialogue", " ".join(parts)

    return "text", f"*{line}*"


def html_to_markdown(html: str, ep: Episode) -> str:
    soup = BeautifulSoup(html, "html.parser")
    content = soup.select_one("div.entrytext")
    if content is None:
        raise ValueError("no se encontro div.entrytext en la pagina")

    writer: str | None = None
    body: list[str] = []
    for p in content.find_all("p", recursive=False):
        for line in _lines_of(p):
            kind, md = _format_line(line)
            if kind == "writer":
                writer = md
            elif kind == "scene":
                body.extend(["---", md])
            else:
                body.append(md)

    header = [f"# The Big Bang Theory \u2014 Series {ep.series:02d}, Episode {ep.episode:02d}: {ep.name}"]
    if writer:
        header.append(writer)
    if not body or body[0] != "---":
        header.append("---")  # separador bajo el titulo cuando no hay escena inicial
    text = "\n\n".join(header + body) + "\n"
    if len(text) < MIN_BODY_CHARS:
        raise ValueError(f"contenido demasiado corto ({len(text)} caracteres)")
    return text


# --------------------------------------------------------------------------
# Descarga
# --------------------------------------------------------------------------

def fetch(url: str, session: requests.Session) -> str:
    last_error = "desconocido"
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            resp = session.get(url, timeout=30)
            if resp.status_code == 200:
                return resp.text
            last_error = f"HTTP {resp.status_code}"
            if 400 <= resp.status_code < 500 and resp.status_code != 429:
                break  # 404 etc.: reintentar no sirve
        except requests.RequestException as exc:
            last_error = f"{type(exc).__name__}: {exc}"
        if attempt < MAX_ATTEMPTS:
            time.sleep(2 ** attempt)
    raise RuntimeError(last_error)


def select_episodes(episodes: list[Episode], only: str | None, series: int | None) -> list[Episode]:
    if only:
        m = re.fullmatch(r"s(\d{1,2})e(\d{1,2})", only.lower())
        if not m:
            raise SystemExit(f"--only debe tener formato sXXeYY (recibido: {only})")
        s, e = int(m.group(1)), int(m.group(2))
        episodes = [x for x in episodes if (x.series, x.episode) == (s, e)]
    if series is not None:
        episodes = [x for x in episodes if x.series == series]
    return episodes


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", help="un solo episodio, formato sXXeYY (ej. s01e01)")
    ap.add_argument("--series", type=int, help="solo una serie (temporada)")
    ap.add_argument("--dry-run", action="store_true", help="lista los archivos sin descargar")
    ap.add_argument("--csv", type=Path, default=DEFAULT_CSV)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    episodes, errors = read_episodes(args.csv)
    episodes = select_episodes(episodes, args.only, args.series)

    names = [e.filename for e in episodes]
    duplicates = {n for n in names if names.count(n) > 1}
    for n in sorted(duplicates):
        errors.append(f"nombre de archivo duplicado: {n}")

    if args.dry_run:
        for e in episodes:
            print(f"{e.filename}  <-  {e.url}")
        print(f"\n{len(episodes)} archivos ({len(errors)} problemas)")
        for err in errors:
            print("ERROR:", err)
        return 1 if errors else 0

    args.out.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT

    downloaded = skipped = 0
    failed: list[str] = list(errors)
    first_request = True
    for e in episodes:
        target = args.out / e.filename
        if target.exists():
            skipped += 1
            continue
        if not first_request:
            time.sleep(PAUSE_SECONDS)
        first_request = False
        try:
            html = fetch(e.url, session)
            target.write_text(html_to_markdown(html, e), encoding="utf-8", newline="\n")
            downloaded += 1
            print(f"OK    {e.filename}")
        except Exception as exc:  # noqa: BLE001 - se registra y se continua
            failed.append(f"S{e.series:02d}E{e.episode:02d} | {e.url} | {exc}")
            print(f"FALLO {e.code}: {exc}")

    log = args.out / "_errors.log"
    if failed:
        log.write_text("\n".join(failed) + "\n", encoding="utf-8", newline="\n")
    elif log.exists():
        log.unlink()

    print(f"\nDescargados: {downloaded} | Omitidos: {skipped} | Fallidos: {len(failed)}")
    if failed:
        print(f"Detalle en {log}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
