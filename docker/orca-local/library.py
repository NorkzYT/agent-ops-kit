"""Build a data-only snapshot of each book-backed profile for skill_view."""
import hashlib
from pathlib import Path
import shutil
import sys

HERE = Path(__file__).resolve().parent
KIT = HERE.parents[1]
sys.path.insert(0, str(KIT / "scripts"))
import knowledge_plan as kp
sys.path.pop(0)


def regular(path):
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("Expected an unlinked knowledge file")
    return path


def text_files(root, extensionless=False):
    if root.is_symlink() or root.resolve() != root:
        raise ValueError("Refusing linked knowledge directory")
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("Refusing linked profile material")
        if not path.is_dir() and (path.suffix.lower() in kp.TEXT_EXTS or extensionless and not path.suffix):
            yield regular(path)


def sources(public, canonical):
    for path in text_files(public / "knowledge"):
        if not path.name.endswith(kp.REF_SUFFIX):
            yield path.stem, path
            continue
        ref = kp.parse_ref(path)
        if ref.get("profile") != public.name or not ref["canonical_rel"].startswith(
                f"sources/{ref['source_id']}/"):
            raise ValueError("Mismatched book reference")
        # Older checkouts recorded a different absolute root. Never follow it.
        # Verify the same relative file and digest in the configured kit store.
        book, error = kp.resolve_ref(dict(ref, canonical_root=str(canonical)), canonical)
        if error or book.suffix.lower() not in kp.TEXT_EXTS:
            raise ValueError("Missing or changed canonical book for " + public.name)
        yield ref["source"], regular(book)


def snapshot(source, destination, canonical=None):
    """Create only specialist SOUL and knowledge files. Never merge Hermes homes."""
    counts = {}
    for public in sorted((source / "profiles").glob("*")):
        name = public.name
        if not kp.PROFILE_RE.fullmatch(name) or name in {"coder", "default"}:
            continue
        relative = Path("skills/knowledge") / (name + "-knowledge")
        learned = public / relative
        if not (learned / "SKILL.md").is_file():
            continue
        soul = KIT / "hermes/profiles" / name / "SOUL.md"
        if not soul.is_file():
            soul = public / "SOUL.md"
        private = destination / name
        skill = private / relative
        skill.mkdir(parents=True)
        shutil.copyfile(regular(soul), private / "SOUL.md")
        for path in text_files(learned, extensionless=True):
            rel = path.relative_to(learned)
            if str(rel) == "SKILL.md" or rel.parts[0] == "references":
                target = skill / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
        index = []
        for title, path in sources(public, canonical or kp.canonical_root()):
            data = path.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            folder = skill / "books" / digest[:16]
            if folder.exists():
                continue
            folder.mkdir(parents=True)
            # Stay below the private relay's single-result limit, even with
            # multi-byte characters. Keep each book losslessly reconstructible.
            data.decode("utf-8")
            start = number = 0
            while start < len(data):
                end = min(start + 8000, len(data))
                while end < len(data) and data[end] & 0xc0 == 0x80:
                    end -= 1
                number += 1
                (folder / f"{number}.md").write_bytes(data[start:end])
                start = end
            if not number:
                raise ValueError("Empty book in " + name)
            index.append(f"{title} | books/{folder.name}/1.md through {number}.md")
        if index:
            (skill / "references").mkdir(exist_ok=True)
            (skill / "references/kit-books.md").write_text(
                "Use skill_view with the numbered file_path for a source passage.\n" +
                "\n".join(index) + "\n", encoding="utf-8")
        counts[name] = len(index)
    return counts


def plugin_files():
    files = {name: HERE / "specialist" / name for name in ("__init__.py", "plugin.yaml", "router.py")}
    files["task_intent.py"] = KIT / "hermes/plugins/model-router/task_intent.py"
    return files
