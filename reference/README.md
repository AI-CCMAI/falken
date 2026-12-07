# Reference implementation (Python)

Code to write Falken applications, and the host that uses them on the agent's behalf. Python's standard library only, so that it fits in OSYR's Buildroot image. MIT licence ([LICENSE-CODE](../LICENSE-CODE)).

```
reference/python/falken/
  app.py      helper to write an application (an MCP server over stdio)
  host.py     the host: permission by risk, confirmation, checks, log, undo, views
  view.py     the window of a view: a terminal that draws what a capability answers
  picture.py  pictures in that window: scaled by ffmpeg, written as sixel
  mcp.py      JSON-RPC over stdio, written by hand (no MCP SDK)
  result.py   the short answer: the contract of `osyr --json` plus say, undo and view
apps/
  notes.json            manifest: name, description and the command that starts the application
  notes/notes_app.py    Notes: Markdown files in ~/Notes
  agenda.json           manifest of Agenda
  agenda/agenda_app.py  Agenda: one iCalendar file, ~/Calendar/agenda.ics
  photos.json           manifest of Photos
  photos/photos_app.py  Photos: the photos in ~/Pictures, albums as lists in ~/Pictures/Albums
  browser.json          manifest of Browser
  browser/browser_app.py  Browser: cog (WPE WebKit) without automation, read and acted on through a web extension
bin/falken-host         launcher from the repository
tests/                  end-to-end tests over real MCP
```

```sh
bin/falken-host caps notes
bin/falken-host call notes.create --args '{"title": "Shopping", "text": "- bread"}' --request "note down: buy bread"
bin/falken-host call notes.add --args '{"note": "shopping", "text": "eggs"}'
bin/falken-host call notes.show --args '{"note": "shopping"}' --print-view   # the view, as text
bin/falken-host undo notes                                                   # takes the last change back
bin/falken-host call notes.delete --args '{"note": "shopping"}'              # → CONFIRM_REQUIRED + token
bin/falken-host call notes.delete --args '{"note": "shopping"}' --confirm TOKEN   # after the user's yes
bin/falken-host log
python3 -m unittest discover -s tests
```

## Decisions (proposed for v0.1)

**An application is an ordinary MCP server.** Each capability is an MCP tool with its standard annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`), derived from its risk. What Falken adds goes in `_meta` with the prefix `falken/`:

| Key | What it is |
| --- | --- |
| `falken/risk` | `read`, `create`, `modify`, `delete`, `send` or `spend` |
| `falken/postcondition` | how to check that the action worked (below) |
| `falken/preview` | the capability can say what it would do without doing it |
| `falken/network` | it needs the network or takes data off the machine |
| `falken/secrets` | parameters that are never written in the log |
| `falken/view` | its answer is something to show the user, not only data (below) |
| `falken/confirm` | `true`: the user is asked before it runs, whatever its risk (Notes' `rewrite`) |
| `falken/undo` | `true`: the capability's successful answers carry an undo, so what it changes can be taken back with the host's undo |
| `falken/listed` | `false`: plumbing the agent is not offered (what undo and the checks call) |
| `falken/risk_by_preview` | `true`: each call's risk is the one its preview gives (`{"risk": ...}`), never below the declared one; the host asks for the preview every time, asks the user when that risk needs it, and runs what the preview fixed (its `args`) either way (Browser's `press`: a plain button modifies, a form sends, a payment spends) |
| `falken/address` | `true`: the capability opens a web address; its preview gives `{url, search, same_site}` without opening it, so the operating system can ask about an address the user did not type before anything leaves (Browser's `open` and `follow`) |

**Safety is the host's, not the application's nor the model's.** The host asks for confirmation for `delete`, `send`, `spend`, any capability with no declared risk and any capability that declares `falken/confirm` (`@app.capability(..., confirm=True)`); the risk stays what it is in the log. Before asking, it calls the capability with `_meta["falken/dry_run"]` to get a preview ("Move the note 'Shopping' to the trash"). The token is good once, for five minutes, and only for that capability with those same arguments. Pending confirmations (which need the whole arguments to run) are kept hashed in `pending.json`, and the expired ones are dropped whenever it is read or written. If the preview's data has an `args` object, the host keeps those as what will run, and runs them when the token comes back; the confirming call must still repeat the arguments it asked with. So "delete the trip note" is confirmed for the note the user was shown (Notes' preview gives its id), even if another note matches the same words by then. It is the convention `osyr update` already uses (`CONFIRM_REQUIRED` + `confirm`).

**Postconditions a program checks** (an open question of the manifesto). A postcondition is a call to a read capability and what is expected of it:

```json
{"call": "state", "args": {"id": "$result.data.id"},
 "expect": {"ok": true, "data": {"exists": true, "rev": "$result.data.rev"}}}
```

`$args.x` and `$result.data.x` are replaced by their values; `expect` is compared by partial match. The host only accepts checks with `read` capabilities. If the application says all went well but the check fails, the answer becomes `NOT_VERIFIED`. The same postconditions later serve the validator and the conformance tests.

**The log.** `~/.local/share/falken/audit.jsonl`, one JSON line per event, each with an id; `falken-host log` shows it in plain words. It keeps what the user asked, the capability, the risk, the session, the arguments (no secrets; a long text, the parameter marked with `contentMediaType`, only as `{"cut": first 60 characters, "chars": length}`, since the work itself is in the application's files), whether it was confirmed, the result, the check and how to undo.

## Decisions of 4 Dec 2026 (proposed: built for OSYR's Notes, not yet confirmed)

They follow from the rules Carlos set for Falken applications in OSYR that day: the agent as a secretary (the user dictates, no screen by default, a view when they ask to see the work), the user looks and chooses but does not edit, everything can be undone, and the work is kept in standard formats.

**Undo is the host's.** A capability that changes something answers with `undo: {call, args}`: the call that takes it back. The host keeps it in the log and offers one order, the same for every application: `undo(app)` runs the last change not yet undone (again: the one before), and writes in the log which entry it undid. An application does not need an "undo" capability, only to be able to go back: Undo belongs to one conversation: log entries carry a `session` (`call(..., session=)`, `undo(..., session=)`, `falken-host ... --session ID`, default `$FALKEN_SESSION`), and with a session only that conversation's changes are taken back; if the others have some and this one none, `NOTHING_TO_UNDO` says so. Without a session it works as before. Notes keeps the version before every change (30 per note; a version of the last 7 days is never deleted to keep to that, and a note never holds more than 200 files) and answers with a call to its unlisted `revert`. The answer to a question left open here before (ask for confirmation when a `modify` has no undo, or keep versions): keep versions.

**Views.** A capability marked `falken/view` (only a `read` one) answers with a `view`: a document (a title and numbered parts) or a list to choose from. The view is data, not code: the host draws it. Here that is a terminal window (`python3 -m falken.view APP`), one per application, opened by the host when such a capability is called; it calls the capability again several times a second, so what the agent changes appears as it is done, with the changed parts marked for a moment. In a view the user looks and chooses (the arrows, Enter on a list to open what it points at, `n` for the numbers, Esc); nothing is edited there. `hide(app)` closes it. With no screen the host answers `NO_VIEW` and the agent tells the content in words. What is on show is one small file in the session's runtime folder; the window holds a lock while it lives. The window drops control characters and invisible format ones (zero-width, direction overrides) from what an application sends. Without `XDG_RUNTIME_DIR`, the runtime folder is `/tmp/falken-<uid>`, used only if it is a real folder, the user's own, mode 700 (made so if it is not there); otherwise the host refuses with a clear error (a view answers `NO_VIEW`).

**References the user can say.** What is shown has numbers the user can speak ("delete the third one"): a note's text is cut in parts (a paragraph, a heading, each list item, a block of code), and the same numbers are the arguments of the capabilities that change it. The numbers are shown by default; `n` hides them.

**A capability's free text is apart.** The parameter that carries text written by the user or the agent (a note's content) is marked in its JSON Schema with `contentMediaType`. A host that turns capabilities into command lines (OSYR's `osyr notes add <note> --text ...`) knows from it which argument must never go among the command's words.

**What a model reads is written for a small one.** The manifest's `description`, each capability's `description`, each parameter's `description` and its `title` (the placeholder a command line shows: `<n>`, `<words>`) are all a host has to tell a model what the application can do. The user's words are never matched against fixed phrases: the model chooses the capability. Each description must stand alone, because a host may offer every capability as a tool of its own (OSYR does: a 4B model chose the right capability far more often among tools named `notes_show`, `notes_find` than among commands listed inside one tool).

**A capability is named `app.capability` in what the application says.** A `hint` or the `instructions` that point at a capability write it as the host's `call` takes it (`notes.show`), with its arguments in words ("notes.get with start 12"), never as the command of one host. Each host spells it the way it offers it to whoever reads: OSYR's chat as the tool `notes_show`, its command line as `osyr notes show`.

**A hint where the choice is made.** What a small model does next depends on the last answer it read more than on the instructions at the top. Notes says what can be done with a note in the answer that lists it, that a note emptied part by part is still there (and what deletes it), that a part written again much shorter was replaced whole.

**Replacing a whole note asks first.** Notes' `rewrite` declares `falken/confirm` and a preview ("Replace everything the note 'Compra' says (5 parts) with a new text"); an empty text is allowed and leaves the note, with its title, with nothing in it. `remove` never takes out every part of a note that has two or more (`WOULD_EMPTY`, nothing changed): to leave it empty the agent uses `rewrite` with an empty text (the user is asked), to get rid of it `delete`.

## What Notes taught

- MCP's annotations do not tell `modify` from `delete`: both are `destructiveHint`. Hence `falken/risk`.
- A note is named by what the user said: its id, its title or a few words of the title, capitals and accents aside. Several matches come back as `AMBIGUOUS` with the candidates; none, as `NOT_FOUND` with the titles there are.
- The id is the file's name and follows the title; an old id keeps working after a rename, so a view that is showing the note, or an agent that learnt the id earlier, still find it. Notes written by hand in `~/Notes` appear like the rest.
- A title reaches the agent cut to 80 characters and without control or invisible characters (the file is not changed): a note's title is text anyone could have written.
- A short line added next to a list item joins the list (the secretary writes "eggs", the note gets "- eggs"); numbered lists are renumbered.
- A search answers with the parts where it found the words, under their numbers, and still answers when one word too many was given.
- Showing and reading are two capabilities (`show`, `get`) that answer with the same parts: a model asked to show a note that only got "it is on the screen" back made up what the note said.
- Names that are also words of the user's content mislead a small model: a capability called `browse` or a parameter called `list` was chosen for "the shopping list". The list to choose from is what `show` does with no note.
- `say` and `hint` are in English, as in the `osyr` CLI. How what is said aloud is localised is still open (principle 9).

## Pending

- The agent must not be able to change the log: the operating system has to guarantee it (another user, or `chattr +a`). Today the user writes it.
- Export the log to OCSF and OpenTelemetry.
- Ask the first time a capability with `falken/network` is used.
- Views beyond a document and a list (a table, a form to confirm or choose among options), and MCP Apps for hosts that have a browser.
- Choosing in a view by voice ("the second one"): today the agent does it through the capability.

## What Agenda decided (6 Dec 2026)

- **One standard file.** `~/Calendar/agenda.ics`, iCalendar as every calendar program writes it; what Agenda does not use (time zones, to-dos, other programs' fields) is written back as it was read, and an event another program wrote is read like the rest (a time zone, a UTC time, a repeating one with days moved or taken out).
- **Days and times as the user said them.** `when` takes "tuesday 17:00", "mañana a las 5 de la tarde", "15 décembre", "2026-12-15 17:00" (English, Spanish, French, German), and every answer writes the date out whole ("Tue 2026-12-08 17:00-18:00"): the model never has to know what day it is, nor count days. What cannot be read is refused with an example; a weekday that does not match the date given ("martes 9" when the 9th is a Wednesday) is refused with "ask the user".
- **An appointment is named by a short id** (a hash of its UID, the same for every day of a repeating one) or by words of its title; `day` picks one of several, and for a repeating one names the one day meant. Changing one day of a repeating one writes it apart as the standard says (`RECURRENCE-ID`); taking one day out, an `EXDATE`; both in the form of the event's own start, so other programs see them.
- **Reminders are the event's alarm** (`VALARM`); a whole-day one is counted from 9:00 of its day. Showing them is the host's: the application gives `notices(from, to)` to whoever keeps the clock.
- **Undo per change.** Each change keeps the events it touched as they were (`~/Calendar/.versions/<stamp>.json`); its undo puts them back, and undoing that is a change too.
- Deleting asks, with what will go said whole ("every day it repeats", or the one day); nothing else asks. Two appointments at the same time are allowed: the answer says so.

## What Music decided (6 Dec 2026)

- **The user's own files, never changed.** Songs are looked for in `~/Music` (`$MUSIC_DIR`) and on every stick
  plugged in (`/run/media/<user>`, `$MUSIC_MEDIA`); links are not followed. Who sings, the album and the track come
  from the file's own tags (ID3v2.2-2.4, FLAC and Ogg/Opus comments, read here with the standard library), or from
  its folders (`Artist/Album/03 Title.mp3`). What was read is kept in `~/.cache/falken/music-index.json` by size
  and time, so a big collection is read once.
- **Find and play in one step.** `play` takes the user's own words (an artist, a song, an album, a playlist, or
  nothing for a bit of everything): a small model does not have to search first and pass ids. A whole artist and
  "a bit of everything" are mixed up; an album plays in its order.
- **A player that outlives the command.** The only part of an application that does: `music_player.py`, started
  as a systemd user unit (or a process of its own session), plays the list with ffmpeg straight to the sound
  server (MP3, FLAC, Ogg, Opus, AAC in OSYR's image) and takes orders through a file and a signal. It ends by
  itself at the end of the list, on `stop`, or after five songs in a row that cannot be played. A song's path
  reaches ffmpeg as `file:<path>`: never read as an option or another protocol.
- **One capability for what is playing.** `control` (pause, resume, next, previous, louder, quieter, stop):
  louder and quieter move the computer's volume, as its keys do, up to 100 %.
- **Playlists are `.m3u8` files** in `~/Music/Playlists`, which any player reads. Making one, or adding to it,
  keeps the version before (`.versions`) and undoes; deleting one asks, and only the list goes, never a song.
- **Seven capabilities** (find, play, control, playing, show, playlist, delete), named so that none is also a
  word the user says about their music ("list" would be).

## What Photos decided (6 Dec 2026)

- **The photos are never changed.** Photos only reads them: no rename, no move, no rotation written back. An album is
  a list, `~/Pictures/Albums/<name>.m3u8` (`#EXTM3U`, `#PLAYLIST:<name>`, a path per line, relative to the album
  when the photo is inside Pictures), so a photo can be in several albums and nothing is copied. Folders the user
  made are not albums but are found by their names.
- **When, from the photo itself.** The Exif block (DateTimeOriginal, GPS), read by hand from JPEG, PNG (`eXIf`),
  WebP and TIFF; else a date in the name (`IMG_20250812_...`, WhatsApp's); else the file's time, and then the answer
  says that date may be when it was copied. HEIC has no reader yet: its date is the name's or the file's.
- **Where, from names.** No map offline: a place is the words of the folders and the file's name ("Playa 2025"). A
  short table of words that name the same thing in several languages (beach, playa, plage...) lets "the beach" find
  "Playa 2025". GPS is given only as coordinates, and a hint says so.
- **Dates in words** (English, Spanish, some French and German): August, agosto de 2024, last summer, el año pasado,
  12 August 2025. A month or a season without its year is the newest one that has photos, and the hint says which
  year it took. A date among the words is read too ("beach in August").
- **"These" and "the third one" are numbers.** Every answer numbers the photos; the last ones found or shown are
  remembered (`~/.cache/falken/photos-last.json`), and `album_add` takes them, all or by number. The window's repeated
  calls do not change them: the window starts the application with `FALKEN_CALLER=view` (a rule for any application
  that remembers what the agent asked last). Showing one photo by number keeps "these" as they were.
- **Six capabilities offered** (`find`, `show`, `albums`, `album_add`, `album_remove`, `album_delete`), names that
  are not words of the user's photos. Deleting an album asks and says the photos stay. Every album change keeps the
  album as it was (`~/Pictures/Albums/.versions`), and undo puts it back.
- **An index** (`~/.cache/falken/photos-index.json`, by path, size and time of the file) so that thousands are
  listed without reading them again. Hidden folders and links are left out; a photo is a regular file.
- **Pictures in the view.** A part of a document may carry an `image` (an absolute path). When the terminal shows
  sixel (asked with `CSI c`, or `FALKEN_SIXEL=1`/`0`) and ffmpeg is there (`FALKEN_FFMPEG` names another), the window
  leaves rows for it, ffmpeg scales it into them (it also turns it as its Exif says), and the window writes sixel
  itself: a fixed palette (6x6x6 and 24 greys), only the rows on the screen. Otherwise the part shows its file's name.
  ffmpeg gets the photo as a file the window opened (`pipe:N`, no link followed) and the reader its first bytes name
  (`jpeg_pipe`, `png_pipe`...): never the name on a command line, never a format that opens other files. Every other
  view is drawn as before.

## What Browser decided (7 Dec 2026)

- **A plain browser, not a driven one.** cog (WPE WebKit) is started without `--automation`, so nothing tells a site
  it is driven (Google refuses to sign in to a WebDriver session, not to the engine). One cog process per tab
  (app id `falken-browser.t<N>`, its window on workspace 2 in a tabbed column); all tabs share one profile,
  cookies in `~/.local/share/falken/browser/cookies.sqlite` and the sites' own storage under `data/` there. Open,
  back, forward and reload go through cog's own remote control (`cogctl`, D-Bus), or from inside the page when that
  is not there. Searches go to DuckDuckGo.
- **Reading and acting: a WebKit web extension** (OSYR's package `falken-browser-ext`, in C), one Unix socket per page
  in `$XDG_RUNTIME_DIR/falken/browser` (mode 700, checked by both sides; only the same user is answered). It speaks
  one JSON object per line (`hello`, `read`, `find`, `item`, `fill`, `press`, `go`, `back`, `forward`, `reload`); its
  reader runs in an isolated script world, so the page cannot see or change it. It refuses password, one-time-code
  and card fields and never reads their values. Its protocol is described at the top of `browser_app.py`; the tests
  use a stand-in (`tests/browser_fake.py`).
- **Ten capabilities**, the plan's names: `open`, `read`, `find`, `follow`, `back`, `forward`, `reload`, `tabs`
  (list, switch, close), `fill`, `press`. Reading and moving are `read`; `fill` is `modify` and undo clears the field
  (only on the same page); `press` is `modify`, `delete`, `send` or `spend` by what the extension says it would do: a
  form that posts, or goes to another site, is `send`, and its preview names the site, the address and every field and
  value that goes (passwords as dots); a card field or words that pay make it `spend`; words that delete, `delete`; a
  search on the same site is a plain press. What is pressed is what was shown: the extension gives a ticket with the
  preview and presses only if the button, its form and the values are still the same.
- **Addresses the user did not type** are the operating system's to ask about (`falken/address`): `open` and
  `follow` have a preview that gives the address and whether a link stays on the same site, computed by the same
  function that opens it. Only `http:` and `https:`; a page that went to another scheme is not read.
- **Later:** bookmarks (`~/Bookmarks.html`), history (`history.tsv`, kept always), downloads (`~/Downloads`), saved
  passwords (encrypted with the login password, filled only when the user presses a key in the window), `sign_in`.
