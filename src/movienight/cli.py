import os
import re
import sys

import click
import questionary

from . import config, db, kanopy, keychain, llm, notes, recommender, tmdb


def get_tmdb():
    token = os.environ.get("TMDB_BEARER") or config.require("tmdb_token")
    return tmdb.TMDB(token)


def get_kanopy_session(cfg):
    """Login to Kanopy if configured. Returns a logged-in client or None."""
    email = cfg.get("kanopy_email")
    if not email:
        return None
    password = keychain.fetch("kanopy", email)
    if not password:
        return None
    client = kanopy.KanopyClient()
    try:
        client.login(email, password)
    except kanopy.KanopyError as e:
        click.echo(f"  (kanopy login failed: {e}; skipping Kanopy)", err=True)
        return None
    library = cfg.get("kanopy_library")
    if library:
        try:
            client.resolve_library(library)
        except kanopy.KanopyError as e:
            click.echo(f"  (kanopy library lookup failed: {e})", err=True)
    return client


def disambiguate(candidates):
    """Use questionary to pick from TMDB search candidates. Returns the chosen
    candidate dict, or None if the user cancelled. Outside a TTY, picks the
    top-popularity match and prints what it picked."""
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    if not sys.stdin.isatty():
        chosen = candidates[0]
        click.echo(
            f"  (no tty — auto-picked top match: {chosen['title']} "
            f"({(chosen.get('release_date') or '?')[:4]}))",
            err=True,
        )
        return chosen
    choices = [
        questionary.Choice(
            title=(
                f"{c['title']} ({(c.get('release_date') or '????')[:4]}) — "
                f"{(c.get('overview') or '')[:70]}"
            ),
            value=c,
        )
        for c in candidates
    ]
    return questionary.select("Which film?", choices=choices).ask()


def rate_one(conn, tmdb_client, title, stars=None):
    """Look up a title on TMDB, disambiguate, prompt for stars if not given,
    persist film + rating. Returns the chosen film dict or None."""
    candidates = tmdb_client.search(title, limit=5)
    chosen = disambiguate(candidates)
    if not chosen:
        click.echo(f"  no match recorded for {title!r}")
        return None
    if stars is None:
        choice = questionary.select(
            f"Rate {chosen['title']!r}:",
            choices=[
                "5 — love it",
                "4 — really good",
                "3 — fine",
                "2 — meh",
                "1 — bad",
                "0 — veto / never again",
            ],
        ).ask()
        if choice is None:
            return None
        stars = int(choice.split(" ", 1)[0])
    keywords = tmdb_client.keywords(chosen["id"])
    db.upsert_film(
        conn,
        chosen["id"],
        chosen["title"],
        (chosen.get("release_date") or "")[:4],
        overview=chosen.get("overview"),
        keywords=keywords,
    )
    db.upsert_rating(conn, chosen["id"], stars)
    conn.commit()
    click.echo(f"  ✓ saved {chosen['title']} ({(chosen.get('release_date') or '????')[:4]}) = {stars}/5")
    return chosen


@click.group()
@click.version_option()
def cli():
    """Personal movie-night recommender."""


@cli.command()
def init():
    """First-run setup: TMDB token, services, DB, Apple Note, seed ratings."""
    cfg = config.load()

    # 1. TMDB token
    token = cfg.get("tmdb_token") or os.environ.get("TMDB_BEARER")
    if not token:
        token = questionary.password(
            "TMDB v4 read-access token (https://www.themoviedb.org/settings/api):"
        ).ask()
        if not token:
            raise click.ClickException("TMDB token required")
    tmdb_client = tmdb.TMDB(token)
    if not tmdb_client.healthcheck():
        raise click.ClickException("TMDB token rejected — check it and retry")
    cfg["tmdb_token"] = token
    click.echo("✓ TMDB token works")

    # 2. Streaming services
    services = cfg.get("services") or config.DEFAULT_SERVICES
    chosen = questionary.checkbox(
        "Streaming services you have:",
        choices=[
            questionary.Choice(s, checked=(s in services)) for s in config.DEFAULT_SERVICES
        ],
    ).ask()
    cfg["services"] = chosen or services

    # 3. Audience filter
    cfg["audience_max_age"] = int(
        questionary.text(
            "Max CSM age recommendation to allow (e.g. 8):",
            default=str(cfg.get("audience_max_age", 8)),
        ).ask()
    )
    cfg["audience_max_violence"] = int(
        questionary.text(
            "Max CSM violence score to allow (0-5, e.g. 3):",
            default=str(cfg.get("audience_max_violence", 3)),
        ).ask()
    )

    # 4. Apple Note
    note_name = cfg.get("apple_note") or questionary.text(
        "Apple Note name (will be created if missing):", default="Movie Night"
    ).ask()
    notes.find_or_create(note_name)
    cfg["apple_note"] = note_name
    click.echo(f"✓ Apple Note {note_name!r} ready")

    # 4b. Shortcut name (for native checklist items)
    shortcut = cfg.get("apple_shortcut") or questionary.text(
        "Name of your `Append Checklist Item` shortcut (in Shortcuts.app):",
        default="MovieNightAppend",
    ).ask()
    cfg["apple_shortcut"] = shortcut

    # 5. DB
    conn = db.connect()
    click.echo(f"✓ DB ready at {db.DB_PATH}")

    # 6. Save config
    config.save(cfg)
    click.echo(f"✓ config saved to {config.CONFIG_PATH}")

    # 7. Bootstrap ratings
    if questionary.confirm(
        "Add some films you love now to seed your taste profile?", default=True
    ).ask():
        click.echo("\nEnter films one at a time. Empty title to finish.")
        while True:
            title = questionary.text("Film title:").ask()
            if not title:
                break
            rate_one(conn, tmdb_client, title.strip())
    conn.close()
    click.echo("\ninit complete. Run `movienight rate <title>` to add more, then `movienight recommend`.")


@cli.command(name="config")
@click.option("--show", is_flag=True, help="Just print current config and exit.")
def config_cmd(show):
    """View or edit streaming services and audience filters."""
    cfg = config.load()
    if show or not cfg:
        for k, v in cfg.items():
            display = "<set>" if k == "tmdb_token" else v
            click.echo(f"  {k}: {display}")
        if not cfg:
            click.echo("(no config — run `movienight init`)")
        return

    services = questionary.checkbox(
        "Streaming services:",
        choices=[
            questionary.Choice(s, checked=(s in cfg.get("services", [])))
            for s in config.DEFAULT_SERVICES
        ],
    ).ask()
    if services is not None:
        cfg["services"] = services
    cfg["audience_max_age"] = int(
        questionary.text(
            "Max CSM age:", default=str(cfg.get("audience_max_age", 8))
        ).ask()
    )
    cfg["audience_max_violence"] = int(
        questionary.text(
            "Max CSM violence:", default=str(cfg.get("audience_max_violence", 3))
        ).ask()
    )
    cfg["apple_shortcut"] = questionary.text(
        "Append-checklist-item shortcut name:",
        default=cfg.get("apple_shortcut", "MovieNightAppend"),
    ).ask()
    cfg["apple_note"] = questionary.text(
        "Apple Note name:",
        default=cfg.get("apple_note", "Movie Night"),
    ).ask()
    config.save(cfg)
    click.echo(f"✓ saved to {config.CONFIG_PATH}")


@cli.command()
@click.argument("service")
@click.option("--debug", is_flag=True, help="Dump raw responses for debugging.")
def auth(service, debug):
    """Interactive login for a streaming service. Currently: kanopy."""
    if service.lower() != "kanopy":
        raise click.ClickException(f"only 'kanopy' supported for now, got {service!r}")

    cfg = config.load()
    default_email = cfg.get("kanopy_email", "")
    email = questionary.text("Kanopy email:", default=default_email).ask()
    if not email:
        return
    password = questionary.password("Kanopy password:").ask()
    if not password:
        return
    library_subpath = questionary.text(
        "Kanopy library subpath (e.g. 'umich' for kanopy.com/en/umich; blank if none):",
        default=cfg.get("kanopy_library", ""),
    ).ask()

    client = kanopy.KanopyClient()
    try:
        login_data = client.login(email, password)
    except kanopy.KanopyError as e:
        raise click.ClickException(f"login failed: {e}")
    if debug:
        import json as _json
        click.echo(f"\n--- login response keys: {sorted(login_data.keys())} ---")
        click.echo(_json.dumps({k: v for k, v in login_data.items() if k != "jwt"}, indent=2))
        click.echo(f"jwt: <{len(client.jwt or '')} chars>\n")
    click.echo(f"✓ logged in as {email}")

    # Resolve library subpath if given (works without auth)
    if library_subpath:
        try:
            inst = client.resolve_library(library_subpath)
            click.echo(
                f"✓ library: {inst.get('name')} "
                f"(domainId={client.domain_id}, webshopId={client.webshop_id})"
            )
        except kanopy.KanopyError as e:
            click.echo(f"  ⚠ library lookup failed: {e}", err=True)

    keychain.store("kanopy", email, password)
    cfg["kanopy_email"] = email
    if library_subpath:
        cfg["kanopy_library"] = library_subpath
    config.save(cfg)
    click.echo("✓ password stored in macOS Keychain (service: movienight-kanopy)")

    # Verify search works
    try:
        results = client.search("Ernest Celestine")
        n = len(results) if isinstance(results, list) else 0
        click.echo(f"✓ search test: {n} results for 'Ernest Celestine'")
        if debug and isinstance(results, list) and results:
            click.echo(f"  first result keys: {sorted(results[0].keys())}")
            click.echo(f"  first result: {results[0]}")
    except kanopy.KanopyError as e:
        click.echo(f"  ⚠ search test failed: {e}", err=True)


@cli.command()
@click.argument("title", required=False)
@click.argument("stars", type=click.IntRange(0, 5), required=False)
def rate(title, stars):
    """Rate films 0-5 (0 = veto, won't resurface).

    Without arguments, drops into an interactive loop: enter a title, pick
    a rating, repeat. Empty title to finish."""
    conn = db.connect()
    tmdb_client = get_tmdb()
    if title is not None:
        rate_one(conn, tmdb_client, title, stars)
    else:
        click.echo("Enter films one at a time. Empty title to finish.")
        while True:
            t = questionary.text("Film title:").ask()
            if not t:
                break
            rate_one(conn, tmdb_client, t.strip())
    conn.close()


@cli.command()
@click.option("--dry-run", is_flag=True, help="Print picks but don't write to Apple Note or DB.")
def recommend(dry_run):
    """Generate 5 movie-night picks from your taste profile, write to Apple Note."""
    cfg = config.load()
    if "tmdb_token" not in cfg:
        raise click.ClickException("not initialized — run `movienight init`")

    conn = db.connect()
    profile = recommender.load_taste_profile(conn)

    if not profile["loved"] and not profile["liked"]:
        raise click.ClickException(
            "no rated films yet — run `movienight rate <title>` for a few films first"
        )

    # Decay snoozes (started a new recommend session) and gather the still-
    # snoozed tmdb_ids so claude doesn't re-suggest them.
    db.decay_snoozes(conn)
    snoozed_titles = db.snoozed_with_titles(conn)
    snoozed_ids = db.snoozed_ids(conn)
    conn.commit()

    # Load items already on the note so claude doesn't suggest them again
    from . import notes_db
    note_name = cfg.get("apple_note", "Movie Night")
    on_note_lines = notes_db.read_checklist(note_name)
    on_note_tmdb_ids = {ln.tmdb_id for ln in on_note_lines if ln.tmdb_id}
    on_note_titles = []
    for tid in on_note_tmdb_ids:
        row = conn.execute(
            "SELECT title, year FROM films WHERE tmdb_id = ?", (tid,)
        ).fetchone()
        if row:
            on_note_titles.append({"title": row["title"], "year": row["year"]})

    # Combine on-note and snoozed for the prompt's "do not suggest" list
    skip_titles = on_note_titles + snoozed_titles
    skip_ids = on_note_tmdb_ids | snoozed_ids

    audience = {
        "primary_age": 9,  # TODO: read from config
        "secondary_age": 2,
        "max_age": cfg.get("audience_max_age", 8),
        "max_violence": cfg.get("audience_max_violence", 3),
    }

    click.echo(
        f"taste profile: {len(profile['loved'])} loved, {len(profile['liked'])} liked, "
        f"{len(profile['vetoed'])} vetoed, {len(profile['seen'])} seen, "
        f"{len(on_note_titles)} on watchlist, {len(snoozed_titles)} snoozed"
    )
    click.echo(f"asking claude for {recommender.CANDIDATE_COUNT} candidates…")

    prompt = recommender.build_prompt(
        profile["loved"], profile["liked"], profile["vetoed"], profile["seen"],
        skip_titles,
        cfg.get("services", config.DEFAULT_SERVICES), audience,
    )
    response = llm.call_json(prompt)
    candidates = response.get("candidates", [])
    click.echo(f"  got {len(candidates)} candidates from claude")

    tmdb_client = get_tmdb()
    kanopy_client = get_kanopy_session(cfg)
    if kanopy_client:
        click.echo(f"  ✓ Kanopy logged in (domain {kanopy_client.domain_id})")
    else:
        click.echo("  (no Kanopy session; run `movienight auth kanopy` to enable)")

    click.echo("enriching via TMDB + CSM" + (" + Kanopy" if kanopy_client else "") + "…")
    enriched = []
    with click.progressbar(candidates) as bar:
        for c in bar:
            enriched.append(recommender.enrich(tmdb_client, c, kanopy_client=kanopy_client))

    # Belt-and-suspenders: drop anything already on the note or currently
    # snoozed (in case claude ignored the prompt's exclusion list)
    pre = len([e for e in enriched if e])
    enriched = [e for e in enriched if not e or e["tmdb_id"] not in skip_ids]
    skipped = pre - len([e for e in enriched if e])
    if skipped:
        click.echo(f"  (dropped {skipped} candidate(s) already on watchlist or snoozed)")

    kept = recommender.filter_and_rank(
        enriched, cfg.get("services", config.DEFAULT_SERVICES), audience
    )
    click.echo(f"\n{len(kept)} candidates passed filtering (of {len(candidates)} from claude).")

    if dry_run:
        click.echo("(dry-run: not writing to Apple Note)")
        return

    # All-15 selection: user picks subset via checkboxes
    choice_objects = [
        questionary.Choice(
            title=(
                f"{e['title']} ({e['year']}) — CSM "
                f"{(e['csm']['age'] if e['csm'] else '?')} — "
                f"{recommender.availability_label(e)} — "
                f"{(e['candidate'].get('reason') or '')[:80]}"
            ),
            value=e,
            checked=False,
        )
        for e in kept
    ]
    selected = questionary.checkbox(
        "Pick which to add to the Apple Note (space to toggle, enter to confirm):",
        choices=choice_objects,
    ).ask()
    if not selected:
        click.echo("(no items selected — nothing written)")
        return

    # Snooze the candidates the user did NOT pick — they won't resurface for
    # the next `db.SNOOZE_DURATION` recommend sessions.
    selected_ids = {e["tmdb_id"] for e in selected}
    snoozed = [e["tmdb_id"] for e in kept if e["tmdb_id"] not in selected_ids]
    if snoozed:
        db.add_snoozes(conn, snoozed)
        click.echo(f"snoozing {len(snoozed)} unpicked candidate(s) for {db.SNOOZE_DURATION} sessions")

    shortcut = cfg.get("apple_shortcut")
    if not shortcut:
        raise click.ClickException(
            "apple_shortcut not configured — run `movienight init` and set the "
            "name of your `Append Checklist Item` shortcut"
        )

    click.echo(f"\nappending {len(selected)} items via shortcut {shortcut!r}…")
    for e in selected:
        line = recommender.render_checklist_line(e)
        try:
            notes.append_checklist_item(shortcut, line)
        except RuntimeError as err:
            click.echo(f"  ✗ {e['title']}: {err}", err=True)
            continue
        recommender.cache_film_in_db(conn, e)
        click.echo(f"  ✓ {e['title']}")
    recommender.record_session(conn, selected)
    conn.commit()
    click.echo(f"✓ done")


@cli.command()
@click.option("--min-stars", type=int, help="Only show ratings >= this.")
@click.option("--stars", type=int, help="Only show ratings exactly equal to this.")
def rated(min_stars, stars):
    """Show films you've rated, grouped by stars (desc)."""
    conn = db.connect()
    where = []
    params = []
    if stars is not None:
        where.append("r.stars = ?")
        params.append(stars)
    elif min_stars is not None:
        where.append("r.stars >= ?")
        params.append(min_stars)
    sql = (
        "SELECT f.title, f.year, r.stars, r.rated_at FROM ratings r "
        "JOIN films f USING(tmdb_id) "
        + (f"WHERE {' AND '.join(where)} " if where else "")
        + "ORDER BY r.stars DESC, r.rated_at DESC"
    )
    rows = conn.execute(sql, params).fetchall()
    if not rows:
        click.echo("(no ratings yet — use `movienight rate <title>` or `movienight sweep`)")
        return
    cur_stars = None
    for r in rows:
        if r["stars"] != cur_stars:
            cur_stars = r["stars"]
            label = {5: "loved", 4: "liked", 3: "fine", 2: "meh", 1: "bad", 0: "vetoed"}.get(cur_stars, str(cur_stars))
            click.echo(f"\n{cur_stars}/5 — {label}")
        click.echo(f"  {r['title']} ({r['year'] or '?'})  — {r['rated_at'][:10]}")


@cli.command()
def sweep():
    """Read the Apple Note, find checked items, prompt for ratings.

    Read-only on the note itself — it never modifies the note, so iCloud
    sharing is preserved. Newly-rated films naturally drop out of future
    `recommend` outputs."""
    from . import notes_db

    cfg = config.load()
    note_name = cfg.get("apple_note") or "Movie Night"

    try:
        lines = notes_db.read_checklist(note_name)
    except FileNotFoundError:
        raise click.ClickException(
            "Notes SQLite store not found — sweep requires running locally on macOS"
        )
    if not lines:
        click.echo(f"no checklist items in note {note_name!r}")
        return

    conn = db.connect()

    # Already-rated tmdb_ids: skip
    rated = {row[0] for row in conn.execute("SELECT tmdb_id FROM ratings").fetchall()}

    checked_with_tag = []
    untagged = []
    for ln in lines:
        if ln.tmdb_id is None:
            untagged.append(ln)
            continue
        if not ln.done:
            continue
        if ln.tmdb_id in rated:
            continue
        checked_with_tag.append(ln)

    if untagged:
        click.echo(
            f"({len(untagged)} note line(s) without tmdb tags — skipped: "
            f"{', '.join(repr(l.text[:30]) for l in untagged[:3])}{'…' if len(untagged) > 3 else ''})"
        )

    if not checked_with_tag:
        click.echo("nothing newly checked.")
        return

    click.echo(f"\n{len(checked_with_tag)} checked item(s) to rate:")
    for ln in checked_with_tag:
        # Pull title from the line text (everything before " (year)")
        m = re.match(r"^(.+?)\s*\((\d{4})\)", ln.text)
        display = m.group(0) if m else ln.text[:60]
        click.echo(f"\n  {display}")
        choice = questionary.select(
            f"  How was {display!r}?",
            choices=[
                "5 — love it",
                "4 — really good",
                "3 — fine",
                "2 — meh",
                "1 — bad",
                "0 — veto / never again",
                "skip — don't rate yet",
            ],
        ).ask()
        if choice is None or choice.startswith("skip"):
            continue
        stars = int(choice.split(" ", 1)[0])
        # Make sure film is in films table
        row = conn.execute(
            "SELECT 1 FROM films WHERE tmdb_id = ?", (ln.tmdb_id,)
        ).fetchone()
        if not row:
            # populate from TMDB
            t = get_tmdb()
            details = t.details(ln.tmdb_id)
            kw = t.keywords(ln.tmdb_id)
            db.upsert_film(
                conn,
                ln.tmdb_id,
                details["title"],
                (details.get("release_date") or "")[:4],
                overview=details.get("overview"),
                runtime=details.get("runtime"),
                keywords=kw,
            )
        db.upsert_rating(conn, ln.tmdb_id, stars)
        conn.commit()
        click.echo(f"  ✓ rated {stars}/5")
    conn.close()
    click.echo(
        f"\nDone. Checked items remain in the note as a watch-history record. "
        f"They won't be re-suggested by `recommend`."
    )


@cli.command()
@click.argument("title")
@click.option("--kanopy-debug", is_flag=True, help="Show all raw Kanopy search results.")
def lookup(title, kanopy_debug):
    """Show TMDB + CSM dossier for one film."""
    from . import csm as csm_mod

    cfg = config.load()
    tmdb_client = get_tmdb()
    candidates = tmdb_client.search(title, limit=5)
    chosen = disambiguate(candidates)
    if not chosen:
        return
    keywords = tmdb_client.keywords(chosen["id"])
    providers = tmdb_client.providers(chosen["id"])
    csm_data = csm_mod.fetch(chosen["title"])

    click.echo(f"\n{chosen['title']} ({(chosen.get('release_date') or '?')[:4]})")
    click.echo(f"  overview: {chosen.get('overview', '')[:200]}")
    click.echo(f"  keywords: {keywords}")
    click.echo(f"  flatrate: {providers['flatrate']}")
    click.echo(f"  rent:     {providers['rent']}")
    if csm_data:
        click.echo(f"  CSM age:  {csm_data['age']}  overall: {csm_data['overall']}/5")
        for cat, s in csm_data["scores"].items():
            click.echo(f"    {cat:18s} {s['score']}/5  {s['teaser'][:60]}")
        click.echo(f"  CSM url:  {csm_data['url']}")
    else:
        click.echo("  CSM: no review found")

    # Kanopy
    kc = get_kanopy_session(cfg)
    if not kc:
        click.echo(f"  Kanopy:   {recommender.kanopy_search_url(chosen['title'])} (not authed)")
    else:
        try:
            results = kc.search(chosen["title"])
        except kanopy.KanopyError as e:
            click.echo(f"  Kanopy:   search failed: {e}")
            return
        if kanopy_debug:
            # Dump the FULL raw response, not just .videos[]
            try:
                import json as _json, urllib.request as _ur, urllib.parse as _up
                params = {"query": chosen["title"], "sort": "relevance", "perPage": 10, "page": 1}
                if kc.domain_id:
                    params["domainId"] = kc.domain_id
                url = "https://www.kanopy.com/kapi/search/videos?" + _up.urlencode(params)
                req = _ur.Request(url, headers={
                    "Authorization": f"Bearer {kc.jwt}",
                    "X-Version": kanopy.X_VERSION,
                    "User-Agent": "Mozilla/5.0",
                    "Origin": "https://www.kanopy.com",
                })
                full = _json.load(_ur.urlopen(req))
                click.echo(f"  raw response top-level keys: {sorted(full.keys()) if isinstance(full, dict) else '(list)'}")
                click.echo(f"  raw response: {_json.dumps(full, indent=2)[:1500]}")
            except Exception as e:
                click.echo(f"  (raw dump failed: {e})")
            click.echo(f"  Kanopy parsed results ({len(results)}):")
            for v in results:
                click.echo(f"    - {v.get('title')!r:50s} videoId={v.get('videoId')}")
        # Apply our matcher
        on_kanopy, kanopy_url = recommender._kanopy_check(kc, chosen["title"])
        if on_kanopy:
            click.echo(f"  Kanopy:   ✓ on UMich Kanopy → {kanopy_url}")
        else:
            click.echo(f"  Kanopy:   ✗ no match in {len(results)} results")
            click.echo(f"            search url: {recommender.kanopy_search_url(chosen['title'])}")


if __name__ == "__main__":
    cli()
