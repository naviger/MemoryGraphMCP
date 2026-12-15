import io
import tarfile

from app.services.commit_source_search import archive_sources, rank_source_windows


def test_commit_archive_search_reads_unchanged_source_and_ignores_unusable_members():
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as stream:
        for path, text in [
            ("repo/api/service.py", "\n".join(["# Header"] * 20 + ["def filter_roadmap(category):",
                    "    return sorted(roadmap_entries, key=lambda entry: entry.start_date or '')"])),
            ("repo/docs/adr/example.md", "Roadmap dates are optional."),
            ("repo/../escape.py", "Out of scope"),
            ("repo/.env", "Hidden settings"),
            ("repo/package-lock.json", "Generated lockfile"),
        ]:
            member = tarfile.TarInfo(path)
            body = text.encode()
            member.size = len(body)
            stream.addfile(member, io.BytesIO(body))
        link = tarfile.TarInfo("repo/linked.py")
        link.type, link.linkname = tarfile.SYMTYPE, "/outside.py"
        stream.addfile(link)

    files = archive_sources(archive.getvalue())
    assert set(files) == {"api/service.py", "docs/adr/example.md"}
    sha = "a" * 40
    [excerpt] = rank_source_windows(files, "How do we sort roadmap entries by start date?", "org/repo", sha, 1)
    assert excerpt.path == "api/service.py"
    assert excerpt.start <= 21 < 22 <= excerpt.end
    assert excerpt.text == "\n".join(files[excerpt.path][excerpt.start-1:excerpt.end])
    assert excerpt.url == f"https://github.com/org/repo/blob/{sha}/api/service.py#L{excerpt.start}-L{excerpt.end}"
