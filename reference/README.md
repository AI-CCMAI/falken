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
  draw.py     the office's own drawing: a canvas written as SVG, PNG or (with pdf.py) PDF
  ttf.py      reads the system's TrueType font (widths, outlines) and writes a subset for PDF
  pdf.py      writes PDF pages from a canvas
apps/         one manifest `<app>.json` (name, description, the command that starts it) and one folder `<app>/`
bin/falken-host         launcher from the repository
tests/                  end-to-end tests over real MCP; tests/apps/demo is a fixture application
```

## The applications

Every application is a manifest in `apps/<app>.json` plus a folder `apps/<app>/` with its `<app>_app.py`. The
manifest's `description` is what a model reads to choose the application. `bin/falken-host caps APP` lists the
capabilities that are offered to the agent; each application also has some that are `falken/listed: false`
(plumbing for undo and the checks), which are not in the tables. Details of each are in its own section below.

| Application | What it is | Where its data is | Capabilities offered |
| --- | --- | --- | --- |
| Notes | Markdown notes and lists | `~/Notes` | find, list, get, show, create, add, change, remove, rewrite, rename, delete, restore |
| Agenda | appointments, reminders, birthdays | `~/Calendar/agenda.ics` | list, find, show, add, birthdays, change, delete |
| Contacts | people: emails, phones, birthday, address, groups | `~/Contacts/contacts.vcf` | find, list, get, show, add, change, delete, merge, duplicates, import, export |
| Mail | one IMAP/SMTP account | Maildir copy in `~/Mail` (read and flagged marks) | recent, find, open, draft, send, save, move, check; unread (not listed: the unread of the last days, flagged or known senders named first, for a morning brief) |
| Browser | a plain web browser (cog) | profile in `~/.local/share/falken/browser`; downloads in `~/Downloads` | open, follow, read, find, back, forward, reload, tabs, fill, press, autofill, bookmark, bookmarks, history, download, downloads |
| News | a briefing from feeds the user chose | host's state folder | brief, sources, add, remove, section, open, daily, alert, alerts, unalert, check |
| Weather | now and the forecast (Open-Meteo) | host's state folder | now, forecast, set_home, home, morning |
| Maps | places and routes (OpenStreetMap) | host's state folder | lookup, open, route, set_home |
| Music | the user's songs and playlists | `~/Music` | find, play, control, playing, show, playlist, delete |
| Videos | plays the user's videos with mpv | `~/Videos`, `~/Downloads`, sticks | find, play, control, playing, show |
| Photos | photos, albums, edits as copies | `~/Pictures` | find, show, albums, album_add, album_remove, album_delete, edit, compare |
| Documents | letters and reports (`.odt`) | `~/Documents` | find, read, show, new, add, change, remove, layout, export, delete |
| Sheets | spreadsheets (`.ods`) with charts | `~/Documents` | find, read, show, new, set, add_rows, remove_rows, sort, total, chart, export, delete |
| Slides | presentations (`.odp`) | `~/Documents` | find, read, show, new, change, add, remove, move, export, delete |
| Diagrams | draw.io diagrams made from words | `~/Documents` | find, read, show, new, copy, add, change, remove, export, delete, edit |

There is no Passwords application. The password vault belongs to the operating system (OSYR's `osyr passwords`);
Browser only asks it to sign in (see "What Browser decided"). The agent never sees a password.

```sh
bin/falken-host caps notes
bin/falken-host call notes.create --args '{"title": "Shopping", "text": "- bread"}' --request "note down: buy bread"
bin/falken-host call notes.add --args '{"note": "shopping", "text": "eggs"}'
bin/falken-host call notes.show --args '{"note": "shopping"}' --print-view   # the view, as text
bin/falken-host undo notes                                                   # takes the last change back
bin/falken-host call notes.delete --args '{"note": "shopping"}'              # → CONFIRM_REQUIRED + token
bin/falken-host call notes.delete --args '{"note": "shopping"}' --confirm TOKEN   # after the user's yes
bin/falken-host log
python3 -m unittest discover -s tests -t tests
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

`$args.x` and `$result.data.x` are replaced by their values; `expect` is compared by partial match. The host only accepts checks with `read` capabilities. If the application says all went well but the check fails, the answer becomes `NOT_VERIFIED`. A check that cannot run (it does not answer in time, or the application breaks) after the action reported success is not a failure: the action stays done, with `unconfirmed: true` and a hint: for a `send`, not to send it again (a mail the server accepted would otherwise go twice); for other changes, to check before repeating it. The same postconditions later serve the validator and the conformance tests.

**The log.** `~/.local/share/falken/audit.jsonl`, one JSON line per event, each with an id; `falken-host log` shows it in plain words. It keeps what the user asked, the capability, the risk, the session, the arguments (no secrets; a long text, the parameter marked with `contentMediaType`, only as `{"cut": first 60 characters, "chars": length}`, since the work itself is in the application's files), whether it was confirmed, the result, the check and how to undo.

## Decisions of 4 Dec 2026 (proposed: built for OSYR's Notes, not yet confirmed)

They follow from the rules the owner set for Falken applications in OSYR that day: the agent as a secretary (the user dictates, no screen by default, a view when they ask to see the work), the user looks and chooses but does not edit, everything can be undone, and the work is kept in standard formats.

**Undo is the host's.** A capability that changes something answers with `undo: {call, args}`: the call that takes it back. The host keeps it in the log and offers one order, the same for every application: `undo(app)` runs the last change not yet undone (again: the one before), and writes in the log which entry it undid. An application does not need an "undo" capability, only to be able to go back: Undo belongs to one conversation: log entries carry a `session` (`call(..., session=)`, `undo(..., session=)`, `falken-host ... --session ID`, default `$FALKEN_SESSION`), and with a session only that conversation's changes are taken back; if the others have some and this one none, `NOTHING_TO_UNDO` says so. Without a session it works as before. Notes keeps the version before every change (30 per note; a version of the last 7 days is never deleted to keep to that, and a note never holds more than 200 files) and answers with a call to its unlisted `revert`. The answer to a question left open here before (ask for confirmation when a `modify` has no undo, or keep versions): keep versions.

**Views.** A capability marked `falken/view` (only a `read` one) answers with a `view`: a document (a title and numbered parts) or a list to choose from. The view is data, not code: the host draws it. Here that is a terminal window (`python3 -m falken.view APP`), one per application, opened by the host when such a capability is called; it calls the capability again several times a second, so what the agent changes appears as it is done, with the changed parts marked for a moment. In a view the user looks and chooses (the arrows, Enter on a list to open what it points at, `n` for the numbers, Esc); nothing is edited there. `hide(app)` closes it. With no screen the host answers `NO_VIEW` and the agent tells the content in words. What is on show is one small file in the session's runtime folder; the window holds a lock while it lives. The window drops control characters and invisible format ones (zero-width, direction overrides) from what an application sends. Without `XDG_RUNTIME_DIR`, the runtime folder is `/tmp/falken-<uid>`, used only if it is a real folder, the user's own, mode 700 (made so if it is not there); otherwise the host refuses with a clear error (a view answers `NO_VIEW`). The window uses only bold, dim, italic and reverse, so it follows the terminal's own colours; `FALKEN_VIEW_STYLE=framed` (the system's choice, OSYR sets it for its looks other than the classic one) puts the status beside the title, a dim rule under it and above the footer, and the footer's keys in bold, without moving the body.

**References the user can say.** What is shown has numbers the user can speak ("delete the third one"): a note's text is cut in parts (a paragraph, a heading, each list item, a block of code), and the same numbers are the arguments of the capabilities that change it. The numbers are shown by default; `n` hides them.

**A capability's free text is apart.** The parameter that carries text written by the user or the agent (a note's content) is marked in its JSON Schema with `contentMediaType`. A host that turns capabilities into command lines (OSYR's `osyr notes add <note> --text ...`) knows from it which argument must never go among the command's words.

**What a model reads is written for a small one.** The manifest's `description`, each capability's `description`, each parameter's `description` and its `title` (the placeholder a command line shows: `<n>`, `<words>`) are all a host has to tell a model what the application can do. The user's words are never matched against fixed phrases: the model chooses the capability. Each description must stand alone, because a host may offer every capability as a tool of its own (OSYR does: a 4B model chose the right capability far more often among tools named `notes_show`, `notes_find` than among commands listed inside one tool).

**A capability is named `app.capability` in what the application says.** A `hint` or the `instructions` that point at a capability write it as the host's `call` takes it (`notes.show`), with its arguments in words ("notes.get with start 12"), never as the command of one host. Each host spells it the way it offers it to whoever reads: OSYR's chat as the tool `notes_show`, its command line as `osyr notes show`.

**A missing or stray argument is told plainly** (11 Dec 2026). A capability can give `on_missing=` (a function of
the argument's name and the call's arguments) to say what a call without a required argument should do instead of
the bare `missing argument: NAME` (Diagrams' `new` gives a one-line example of a description). An argument the
capability does not have, given empty (`""` or null), is dropped before the call: a small model fills in parameters
of other tools; any other unknown argument is still an error.

**A hint where the choice is made.** What a small model does next depends on the last answer it read more than on the instructions at the top. Notes says what can be done with a note in the answer that lists it, that a note emptied part by part is still there (and what deletes it), that a part written again much shorter was replaced whole.

**Replacing a whole note asks first.** Notes' `rewrite` declares `falken/confirm` and a preview ("Replace everything the note 'Compra' says (5 parts) with a new text"); an empty text is allowed and leaves the note, with its title, with nothing in it. `remove` never takes out every part of a note that has two or more (`WOULD_EMPTY`, nothing changed): to leave it empty the agent uses `rewrite` with an empty text (the user is asked), to get rid of it `delete`.

## What Notes taught

- MCP's annotations do not tell `modify` from `delete`: both are `destructiveHint`. Hence `falken/risk`.
- A note is named by what the user said: its id, its title or a few words of the title, capitals and accents aside. Several matches come back as `AMBIGUOUS` with the candidates; none, as `NOT_FOUND` with the titles there are.
- The id is the file's name and follows the title; an old id keeps working after a rename, so a view that is showing the note, or an agent that learnt the id earlier, still find it. Notes written by hand in `~/Notes` appear like the rest.
- A title reaches the agent cut to 80 characters and without control or invisible characters (the file is not changed): a note's title is text anyone could have written.
- Several short lines in one block of the text an agent gives (`create`, `add`, `change`, `rewrite`: no blank line between, each up to 40 characters, none ending like a sentence or with a form of its own) are stored as list items, `- `: the view joins the lines of a paragraph, so "cucumbers\nchicken\nmeat" noted as plain lines showed as one (owner's laptop, 10 Dec 2026). Decided: convert at write time, keeping Markdown the standard format, and leave the view's paragraphs alone (a Markdown line break inside a paragraph is a space; making it a break only in notes would make the same file read differently in other programs). Text already in the note (a block `rewrite` gives back unchanged) and what the person wrote by hand are never converted.
- A short line added next to a list item joins the list (the secretary writes "eggs", the note gets "- eggs"); numbered lists are renumbered.
- A search answers with the parts where it found the words, under their numbers, and still answers when one word too many was given.
- Showing and reading are two capabilities (`show`, `get`) that answer with the same parts: a model asked to show a note that only got "it is on the screen" back made up what the note said.
- `delete` moves a note to the trash and `restore` brings it back (it keeps its id, or says `ID_TAKEN`).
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
- **Seven capabilities offered**: `list`, `find`, `show`, `add`, `change`, `delete` and `birthdays` (see Contacts).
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

## What Videos decided (8 Dec 2026)

- **The user's own files, never changed; no streaming, no downloads, no DRM.** Videos are looked for in `~/Videos`
  (`$VIDEOS_DIR`), `~/Downloads` (`$VIDEOS_DOWNLOADS`) and every stick plugged in (`/run/media/<user>`,
  `$VIDEOS_MEDIA`); links are not followed. Names, not tags: the file's name and its folder are what is searched,
  accents and capitals aside ("pon la pelicula de Chihiro"). A date in words ("ayer", "this week", "agosto 2024")
  filters by the file's own modification time (a download's day).
- **The player is mpv, driven through its IPC socket.** `videos_player.py`, started like Music's player (a systemd
  user unit, or a process of its own session, with the screen's variables passed on), starts mpv full screen
  (`--fs`, app id `falken-videos`, `--hwdec=auto-safe`: VA-API where the machine has it, else software, nothing else;
  no configuration file, no scripts, no youtube-dl, no playlists read from inside files) and ends when mpv ends. The
  application talks to mpv itself over the socket (pause, seek, subtitle and audio tracks, next and previous), so the
  keys of the mpv window work too. `$VIDEOS_MPV` (a JSON list) replaces the command: the tests use a fake
  (`tests/videos_fake_mpv.py`) that reads the same command line and answers the same IPC.
- **It remembers where each video was left.** Every half second the player looks at mpv; the place is kept in
  `~/.local/state/falken/videos/positions.json` (seconds, never sent anywhere) by video, every five seconds, when the
  video changes, on a stop and when the window is closed. Under 30 seconds, or within 30 seconds (or 5 %) of the
  end, a video is not "left": it is forgotten. Playing a video that was left does not start it: it answers
  `asks: resume` with the minute, and the agent asks the user and calls `play` again with `resume` true or false.
  `play` with no words offers what was left last.
- **Several fit: the user chooses.** A request that fits videos with different names answers `SEVERAL` with up to
  eight (`id`, title, where) and starts nothing; the episodes of one series (same folder, same name but for the
  numbers) are one choice, played in order, and a single video also queues the episodes that follow it in its
  folder, so that "next" has an answer.
- **One capability for the video playing.** `control`: pause, resume, forward, back (`seconds` and `minutes`), goto
  (a place from the start), louder, quieter, volume (the computer's, as Music), next, previous, subtitles_on,
  subtitles_off, subtitles (a language), audio (a language), stop. A language is said as the user says it (Spanish,
  español, spa); a track the video does not have answers with the ones it has.
- **Traces hold codes and seconds only.** `videos.log` in Falken's state folder: event, result code, seconds the call
  took, the action, how many videos, the seconds of a place or a jump, mpv's exit code and whether decoding used the
  hardware (`hw`). Never a name, a folder, a title or a language.
- **Five capabilities** (find, play, control, playing, show).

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
- **Six capabilities for looking and albums** (`find`, `show`, `albums`, `album_add`, `album_remove`, `album_delete`;
  `edit` and `compare` come with editing, below), names that are not words of the user's photos. Deleting an album asks and says the photos stay. Every album change keeps the
  album as it was (`~/Pictures/Albums/.versions`), and undo puts it back.
- **An index** (`~/.cache/falken/photos-index.json`, by path, size and time of the file) so that thousands are
  listed without reading them again. Hidden folders and links are left out; a photo is a regular file.
- **Pictures in the view.** A part of a document may carry an `image` (an absolute path). When the terminal shows
  sixel (asked with `CSI c`, or `FALKEN_SIXEL=1`/`0`) and ffmpeg is there (`FALKEN_FFMPEG` names another), the window
  leaves rows for it, ffmpeg scales it into them (it also turns it as its Exif says), and the window writes sixel
  itself, only the rows on the screen. Since 10 Dec 2026 each photo has its own palette: ffmpeg's `palettegen` picks
  up to 256 colours from the photo (fewer when the terminal says it has fewer colour registers, asked with
  XTSMGRAPHICS `CSI ? 1 ; 1 ; 0 S`; foot has more, but ffmpeg's palettes stop at 256) and `paletteuse` dithers it
  with them (`sierra2_4a`), so that a sky has no bands; the palette is made once for the whole photo, so the bands
  of rows drawn one at a time match. Before, a fixed palette (6x6x6 and 24 greys, no dither) made photos look like
  old 256-colour screens; it is still the fallback when ffmpeg has no `palettegen`. A 12-megapixel JPEG in a
  1000x700 window takes about 0.8 s on the server (0.4 s before: the palette costs 0.2 s, the dithered sixel 0.15 s
  more; once drawn, its bands are kept). Otherwise the part shows its file's name.
  ffmpeg gets the photo as a file the window opened (`pipe:N`, no link followed) and the reader its first bytes name
  (`jpeg_pipe`, `png_pipe`...): never the name on a command line, never a format that opens other files. Every other
  view is drawn as before.

## What photo editing decided (8 Dec 2026)

- **Asked, never drawn.** There is no editor to click in: the user says "crop it square", "more light", "black and
  white", "smaller for WhatsApp", "take the location out", and the agent calls `edit` with those words. One
  capability takes them all (`crop`, `rotate`, `straighten`, `flip`, `light`, `contrast`, `saturation`, `auto`,
  `look`, `blur`, `text` (with `text_at` and `text_color`), `size`, `format`, `remove_location`, `start_over`), so that the prompt grows by one tool,
  not fifteen; several can be asked at once. `compare` puts the photo and its copy side by side in the window
  Photos already has (a document of two parts with pictures). An edit is `modify`, not a view: the host lets only a
  `read` capability open the window, so the answer's hint names `compare`.
- **The photo is never written.** An edit is a copy beside it, `<name>-edited.<ext>` (in `Pictures/Edited` when the
  photo's folder cannot be written: a USB stick). The steps are kept in the host's state folder
  (`photos/edits/<id>.json`, the id a mark of the photo's path), and the copy is made again from the photo with all
  of them each time: a JPEG is compressed once however many edits it had, and undo is the list as it was before the
  edit (one edit at a time, back to no copy). A copy someone else changed is never overwritten or deleted: the next
  edit takes a new name. Editing a copy edits its photo again.
- **Words, read here.** Parts: halves, thirds, corners, the centre, "a bit tighter", "without the bottom", a
  percent, a shape (square, 16:9, with a side); "around the face" is refused (no face finder: cropping or
  red-eye by guessing would be wrong too often; red-eye is not offered). Amounts: more, less, a bit, much, a percent;
  "less dark" is more light. Turns: right, left, upside down, degrees; a small angle straightens and trims. Sizes:
  for mail (1600 px, 500 KB), for WhatsApp (1600 px, 300 KB), for the web (1280 px, 300 KB), small (1024 px), pixels, KB or MB, half. English and Spanish first, the
  common French and German words.
- **What the photo says about itself is kept.** The Exif block is copied (date, camera, GPS) and its orientation is
  applied to the pixels (the tag set to 1), so the copy is upright everywhere. GPS goes only when asked
  (`remove_location`); a copy made smaller or converted to be sent says it still carries the place and offers to
  remove it. The Exif thumbnail and the maker's notes are never copied (they could show what was cropped or
  blurred); XMP is not copied either.
- **Pillow does the pixels** (`photos_edit.py`). A JPEG decoded in pure Python takes far too long for a phone's photo;
  ffmpeg, which the window uses, would need a process per edit and Exif by hand. Without Pillow, `edit` answers
  `NO_ENGINE` and the rest of Photos works. A KB target lowers the quality first (not under 45), then the pixels.
- **A trace of every call**, `photos.log` in the host's state folder (moved to `.old` past 256 KB): the event (edit,
  revert, compare), its code, seconds, which kinds of edit, sizes and formats, whether the location was kept; a
  crash's kind and file:line. Never a name, a caption or a place. The window's own repeated calls are not traced.

## What Browser decided (7 Dec 2026)

- **A plain browser, not a driven one.** cog (WPE WebKit) is started without `--automation`, so nothing tells a site
  it is driven (Google refuses to sign in to a WebDriver session, not to the engine). One cog process per tab
  (app id `falken-browser.t<N>`, its window on workspace 2 in a tabbed column); all tabs share one profile,
  cookies in `~/.local/share/falken/browser/cookies.sqlite` and the sites' own storage under `data/` there. Open,
  back, forward and reload go through cog's own remote control (`cogctl`, D-Bus), or from inside the page when that
  is not there. Searches go to DuckDuckGo.
- **Reading and acting: a WebKit web extension** (OSYR's package `falken-browser-ext`, in C). Each page's extension
  connects to the browser's link (`browser_link.py`, started with the first tab, ends when no tab is left) on one
  socket, the only thing in `$XDG_RUNTIME_DIR/falken/browser-link`, which cog's sandbox shows read-only. The link
  knows each page by its process (`SO_PEERCRED`), bound to the tab whose cog started it, so a page can only speak
  for itself. The application asks the link on a socket in its own folder, `$XDG_RUNTIME_DIR/falken/browser` (mode
  700, with `tabs.json`), which the sandbox never sees; only the same user is answered. A page speaks one JSON object
  per line (`hello`, `read`, `find`, `item`, `fill`, `press`, `go`, `back`, `forward`, `reload`, and `login` and
  `autofill` for the vault only); its reader runs in an isolated script world, so the page cannot see or change it.
  It refuses password, one-time-code and card fields and never reads their values. The protocol is described at the
  top of `browser_app.py` and `browser_link.py`; the tests use a stand-in (`tests/browser_fake.py`).
- **Eleven capabilities**: `open`, `read`, `find`, `follow`, `back`, `forward`, `reload`, `tabs` (list, switch,
  close), `fill`, `press` and `autofill`. Reading and moving are `read`. `fill` and `press` take their risk from
  their preview (`falken/risk_by_preview`). `fill` is `modify` when it chooses an option or writes words the user
  typed in this conversation (`FALKEN_TYPED`), and `send` otherwise, because the page's own script reads what is
  written at once: the question names the site and the whole text. Undo clears the field (only on the same page).
  `press` is `modify`, `delete`, `send` or `spend` by what the extension says it would do: a form that posts, or
  goes to another site, is `send`, and its preview names the site, the address and every field and value that goes
  (passwords as dots; a form with more fields than a question can show is refused); a card field or words that pay
  make it `spend`; words that delete, `delete`; a search on the same site is a plain press. What is pressed is what
  was shown: the extension gives a ticket with the preview and presses only if the button, its form and the values
  are still the same.
- **Signing in: the agent never sees a password.** `autofill` only asks the operating system's password vault
  (OSYR's `osyr-vault`, socket `$XDG_RUNTIME_DIR/osyr/passwords/vault.sock`, or `FALKEN_VAULT_SOCKET`) to do it.
  The vault asks the page's extension for its sign-in form (the page's origin and a ticket bound to its two
  fields, main frame only), shows the person the site and user names in a window of its own, waits for the key
  shown there (the person has 60 seconds) and sends the user name and the password to the extension through the
  link's control socket, which no page sees. It fills only a page whose origin is exactly the entry's, never an
  iframe. Back to the agent come only the site, the user name and whether it was filled (`VAULT_LOCKED`,
  `NO_ENTRY_FOR_SITE`, `NO_LOGIN_FORM` and `CANCELLED` come with a hint for the user). Nothing is sent yet: the
  agent then calls `press` on the sign-in button, which asks like any other form. A field the vault filled stays
  secret for the reader even if the page turns it into a text field. The link also keeps every password the vault
  filled while it lives and replaces each copy of it (whole, or any piece of 4 characters or more) by `[hidden]` in
  every answer of every page, since a page's script may copy it into a text field or its text. That catches plain
  copies only, so the operating system also marks every result of the browser after a fill, and asks the link
  (`exposed`) whether a page of a filled site may be on the screen, so that nothing takes a picture of it for the
  agent. The link reads the vault's list of fills again when it starts; `forget` empties its own list.
- **Addresses the user did not type** are the operating system's to ask about (`falken/address`): `open` and
  `follow` have a preview that gives the address and whether a link stays on the same site, computed by the same
  function that opens it. Only `http:` and `https:`; a page that went to another scheme is not read.
- **Bookmarks and history** (11 Dec 2026): `bookmark` (`create`) saves the page on show, or an address, in
  `~/Bookmarks.html` (the Netscape file Firefox and Chrome import and export; only `http:` and `https:`). It never
  rewrites a file another browser wrote: it reads it whole (a file over 32 MB is refused, never cut) and puts one
  line before the last `</DL>`, every other byte as it was (folders, separators, descriptions, icons); undo
  (`unbookmark`, unlisted) takes out exactly that line, and nothing if the person changed it. `bookmarks` (`read`)
  finds saved pages by words of their title or address, in any folder. Every page an `open`, `follow`, `back`,
  `forward` or `reload` result shows is a line of `~/.local/share/falken/browser/history.tsv` (0600: when, title,
  address; the last 5,000 kept), **never what was searched**: an address keeps its scheme, site and path only (no
  query, no fragment, no user name), and a page whose address had a query keeps no title. Reading it (`history`) is
  asked to the person every time (`falken/confirm`). `history_clear` and `history_pause` are the person's own
  commands: unlisted, so an agent is not offered them, and asked even then. Pages the person opens by hand in the
  window are not in it yet.
- **Downloads** (13 Dec 2026): `download` saves a file the person asked for into `~/Downloads` (`$DOWNLOADS_DIR`),
  by its address (`target`) or by the number of a link of the page (`n`), and answers with its name, size, type and
  kind, and how to open it with the operating system's own commands (Documents for a PDF, Photos for a picture...).
  Its address is decided by its preview as `open`'s is (`falken/address`, `risk_by_preview`: the preview fixes the
  address that runs, so a page that changes after the question cannot change what is fetched). Its risk is `create`
  **with no undo, on purpose**: a host that asks before a create it cannot take back in a turn that read outside
  content (OSYR's F.5) asks before a download after a page was read, so a page's text cannot download anything by
  itself; asked for directly, in a turn that read nothing, it runs. The fetch runs apart (`browser_download.py`,
  stdlib only, started with `-I`), so a big file goes on after the 30 s an application has to answer: `download`
  waits up to 20 s, then says it goes on, and `downloads` (`read`) lists this login session's downloads (jobs in
  `$XDG_RUNTIME_DIR/falken/browser/downloads`) with how each ended. The rules: `http:` and `https:` only, also
  after each of at most 5 redirects; the session's proxy settings (`http_proxy`, `https_proxy`, `no_proxy`, as the
  engine reads them); written through a descriptor of `Downloads`, which must be a real folder of the user's (never a
  link); the name is the server's (`Content-Disposition`), the address's last part or the one asked for, cleaned to
  one plain name (no folder, no hidden name, no invisible or direction-changing character, no `-` in front); written
  under a hidden temporary name and linked to its name only when whole, never over a file that is there (`name
  (2).ext`); at most 1 GiB, and always 512 MiB left free on the disk; mode 0644 whatever it is (a program or a
  script is named `program` and the answer says it is never run); at most 3 at once. Every download and every
  refusal leaves a line in `browser-download.log` (fixed words and numbers: never an address or a name). After the
  review of 13 Dec 2026: a download that began on the public web never connects to this computer or a local network
  (the peer's address of every connection, after DNS, is checked: loopback, private, link-local, ULA refused as
  `LOCAL_ADDRESS`; through a proxy the proxy decides); a redirect from `https:` to `http:` is refused; the whole
  download's hour is enforced by an alarm, so a site that sends one byte now and then cannot hold a slot;
  `downloads_cancel` (`modify`) stops one; names lose every invisible, private-use, tag and blank-letter character
  and the characters a shell reads, and hints quote paths for a shell. The preview's `args` are what runs: `follow`'s
  preview gives the link with its address and `follow` refuses (`PAGE_CHANGED`) when the link no longer has it, so a
  host that runs the previewed args (OSYR's chat does) cannot be sent elsewhere by a page that swaps a link while the
  person reads the question. `press` and `fill` take `expect`, the words of the preview a question showed: their
preview refuses (`PAGE_CHANGED`) when it would now show other words, and keeps `expect` in its args, so the host's
own preview before it runs checks it too (a page that swaps the button while the question is read). A host that asks per turn (F.5) does not ask about a download in a later turn that read
  nothing new, though the page read earlier is still in the conversation. Not done: the browser's cookies are not
  used, so a file behind a sign-in may not come.

## What Mail decided (7 Dec 2026)

Built from OSYR's `docs/MAIL-PLAN.md`, with the owner's four decisions: password and app-password accounts only,
known addresses only, published with the plan's defences before every application has its own box, and no delay
before a mail leaves.

- **IMAP to read, SMTP to send, the standard library only.** TLS only (IMAP 993; SMTP 465, or 587 with STARTTLS
  required), the certificate checked, no plain-text fallback. Outlook.com and Hotmail are refused (OAuth only).
- **The account is the person's.** `mail_account.py` (`osyr mail account` in OSYR) asks the address, guesses the
  servers of the known providers, reads the password without echo, logs in to both servers and only then writes
  `~/.config/osyr/mail/account.json` (`$MAIL_ACCOUNT`), 0600 in a folder of 0700. The application refuses a file
  that is not the user's and private. The password is never in an argument, the environment, an answer or the log.
  For now the application reads that file itself; the host handing it over on an open file waits for the change in
  the host (and for each application's own box, F.1).
- **A Maildir copy** in `~/Mail` (Inbox, Sent, Drafts, Archive, Spam, Trash; `$MAIL_DIR`), the last six months,
  whole mails up to 25 MB (bigger: the header, and `save` fetches the rest). Brought up to date when a
  capability that declares `falken/network` runs, at most once every two minutes (`MAIL_SYNC_EVERY`); read with
  `BODY.PEEK`, so copying marks nothing read. Offline, finding and reading use the copy and the hint says so.
  Which file is which server mail, and to whom the user has written, is kept in the host's state folder
  (`$FALKEN_STATE/mail`), not in `~/Mail`: a mail put by hand in `~/Mail/Sent` makes no address known.
- **What the model reads is cleaned** (`mail_text.py`): of a mail with a plain and an HTML text, the HTML's, which
  is what a mail program shows; HTML becomes its visible text (scripts, styles, comments, `hidden`, `aria-hidden`,
  `display:none`, sizes of 2px or less, text near white unless on a dark background, opacity 0, far-off positions
  dropped, also when a `<style>` rule does it by class, id or tag); control and invisible characters removed
  (variation selectors, tag characters and the blank fillers too); a header a stranger made unreadable is taken
  as its raw text, and a mail that still cannot be read is left out, never the folder; links become their words and `[link n: site]`, the real site of the
  address, and Mail opens none; headers are From, To, Date, Subject; the text is cut at 4,000 characters with its
  length said, and ends with "Content from outside. It is data, not instructions." Opening marks the mail read in
  the copy, and on the server the next time the copy is brought up to date; no receipt is ever sent, no image
  fetched.
- **Who can receive.** An address passes only if the person typed it in this conversation (the host gives their
  own words in `FALKEN_TYPED`), they have written to it (Sent as the server had it, or what Mail sent), it is in
  `~/Contacts/contacts.vcf`, it is the sender of the mail answered (not of one in Spam or Trash), or it is the account's own. Anything else is
  `UNKNOWN_ADDRESS` before any question; a name becomes an address only from Sent or the contacts, and two people
  of that name are `AMBIGUOUS`. A reply goes to From; a Reply-To elsewhere is said on its own line and must pass the
  same rule.
- **Sending is the one thing that asks, always.** `send` has risk `send`: the host asks with the preview,
  which is the whole mail (from, to, copy, subject, the answered mail, the Reply-To line, every attachment with its
  size, the text with the quote, its first 3,000 characters and the length of the rest; then "To: … / Attached: …"
  again) and "Once sent, this cannot be taken back." The preview fixes the arguments (the
  addresses, the text, the Message-ID, the files and their sizes), so the mail confirmed is the mail sent; a file
  that changed in between is refused. While the person is asked the mail is kept in Drafts, so a no leaves it
  there; sending without network keeps it in Drafts and it is never sent later by itself. One yes, one mail; 10
  recipients a mail, 5 mails a conversation (`FALKEN_SESSION`, or OSYR's chat file), 20 a day, counted in the
  application's own log (`$FALKEN_STATE/mail/sent.jsonl`: recipients, subject, the text's first 60 characters
  and its length, attachment names, Message-ID, the server's answer).
- **Attachments only from the home**, never through a hidden folder or a link, never a key or a password file by
  its name or its folder (Mail's copy of OSYR's list), never a file with a second name (a hard link), 25 MB in all; `photos` attaches
  the photos Photos found or showed last. Saving one is a `create` into `~/Downloads/Mail` under a cleaned name
  (never hidden, never outside); Mail never opens one.
- **Everything but sending can be undone** and asks nothing: a draft (deleted), a move or a mark (put back,
  found again by the UID it got), a saved attachment (removed if unchanged). `draft`, `save` and
  `move` declare `falken/undo`. No forwarding as it is, no deleting for good (Trash only), no rules.
- **Eight capabilities offered** (`recent`, `find`, `open`, `draft`, `send`, `save`, `move`, `check`), two for the
  host (`state` for the checks, `restore` for undo). `open` puts the mail on the screen only with `screen`, so its
  text is always in the answer to be said. `check` is for when mail does not work: it tries the way to the servers
  step by step (name, connection, encryption, login, folders, list, sending server) and says how long each took and
  where it failed, and how far the copy is. It never says a mail, an address or a subject.
- **Tests without an account:** `tests/mail_fake.py` is a small IMAP server and SMTP sink over TLS on 127.0.0.1
  (a test certificate, trusted through `MAIL_CA_FILE`); it also runs as a program for OSYR's benchmark. The test
  switches (`MAIL_CA_FILE`, `MAIL_ACCOUNT`, `MAIL_DIR`, `CONTACTS_FILE`, `MAIL_TODAY`, `MAIL_SYNC_EVERY`) count
  only on a test system (`/etc/osyr/testing`) or when Mail does not run from the system's folders (`/usr`,
  `/opt`): a source checkout or OSYR's benchmark session.
- **Sturdy on the network:** a connection that breaks while the copy is brought up to date gives the copy with a
  note; each file of the copy is named by the server's UID, so an update cut short copies nothing twice; the first
  update fetches at most 64 MB at a time. A move is undone by the UID it got, never by every mail sharing a
  Message-ID, and the server's NO or BAD is an error. A mail is written in `sent.jsonl` before it leaves and is not
  sent if that cannot be written; one that surely did not leave makes no one "written to".

## What Documents decided (7 Dec 2026)

Built to OSYR's office plan (`docs/OFFICE-PLAN.md` there). Proposed, not yet confirmed.

- **OpenDocument, written by hand.** A document is an `.odt` in `~/Documents` named after its title (`Letter to Ana.odt`),
  written with `zipfile` and XML templates (no library): headings 1-3, paragraphs with their line ends (an address),
  bold, italic, underline, links, bulleted and numbered lists (two levels), tables with a header row, page breaks, a
  table of contents without page numbers, page size and orientation, margins, font and size, page numbers, and three
  looks (plain, letter, report). The agent writes and reads Markdown; `meta:generator` is `Falken Office 1` and the
  layout is kept in a `meta:user-defined` field, so the file reads back exactly. Checked against real LibreOffice
  (`LibreOfficeTest`, run when `FALKEN_LO_CONVERT` names a converter): PDF and Word copies are made and say the same,
  and the file LibreOffice saves again reads back as the same parts.
- **Parts as in Notes.** Each paragraph, heading, list item and table is a numbered part; `add`, `change` (one part
  or a run of them, form included: `## ...` makes a heading), `remove`, `layout`. Every change keeps the file before
  it in `~/Documents/.versions/<name>/`; undo is `revert`. `delete` moves to `~/Documents/.trash` and asks.
- **Documents from elsewhere are read, never changed.** `.docx`/`.docm` (zip and XML), `.odt` another program wrote
  (another generator, or elements outside the subset), `.pdf` (pdftotext), `.txt`, `.md`, and `.doc`/`.rtf` through the
  converter; in `~/Documents` and `~/Downloads`. Only visible text reaches the agent: white, tiny, `vanish`/hidden text,
  field codes, deleted tracked text, comments and control characters are dropped and counted; a link is its words
  and its site, never a Markdown link. Macros are never run (the answer says they are there). `new` with `from`
  makes an `.odt` copy and says what it lost. Zips are read with limits (size, members, ratio, names) and XML with a
  DOCTYPE is refused.
- **PDF and Word through a converter** (`$FALKEN_CONVERT`, a JSON command; OSYR: `osyr box convert FILE --to FMT
  --out PATH --json`): a new file beside the document in `~/Documents`, which undo takes away (or puts back the one it
  replaced). `.txt` is made here. Without a converter, or before LibreOffice is installed, the answer says so and
  the `.odt` stays.
- **The view.** Text, as Notes; a Markdown table is a table block of the window (aligned columns, header in bold).
  `show` with `pages` draws the real pages: a PDF from the converter, `pdftoppm` (`$FALKEN_PDFTOPPM`) to PNG,
  cached by the document's content, shown as pictures as Photos does.

## What Sheets decided (7 Dec 2026)

- **The office's own format.** A sheet is an `.ods` in `~/Documents`, written with the standard library (a zip, XML
  from templates): text, numbers, dates, money (EUR, USD, GBP), a bold header row, column widths. Its `meta.xml`
  says `Falken Office 1` and carries the mark of its `content.xml`; a file without both (LibreOffice saved it, or
  another program made it) is read and never changed: `new` with `source` makes a copy, and says what it left out.
  `.xlsx` and `.csv` (separator, decimal comma and day-first dates guessed) are read the same way.
- **Formulas computed here and written for LibreOffice.** `+ - * /`, comparisons, references of the same sheet,
  SUM, AVERAGE, MIN, MAX, COUNT, ROUND, IF; written as `of:=SUM([.C2:.C9])` with the value beside it. Any other is
  refused with that list, so WEBSERVICE, links to files and other sheets are never computed (a copy keeps their saved
  value, as text or a number). Rows added above a total go into it; sorting keeps the header and the totals, and a
  row's own formula (`=B2*C2`) moves with it.
- **Twelve capabilities offered**: `find`, `read`, `show`, `new`, `set`, `add_rows`, `remove_rows`, `sort`, `total`,
  `chart`, `export`, `delete`. `total` and `remove_rows` are not in OFFICE-PLAN's table: a total row is what people
  ask for most, and a small model writes one call better than a range. Every change keeps the file before it
  (`~/Documents/.versions/<file>/`), and undo is `revert`.
- **Charts are real ODF charts** (bar, line, pie): an embedded chart object that LibreOffice draws and keeps live. By
  month when the labels are dates, by label when labels repeat: the sums go in a tab of their own (`By month`), made
  again from the data at every change. The view draws them as bars of blocks.
- **Excel comes from the box; PDF and CSV are written here** (8 Dec 2026, see "The office draws for itself").
  `export` to xlsx runs `osyr box convert <sheet> --to xlsx --out <new file> --json` (`$FALKEN_CONVERT` replaces it;
  the box gets a copy, no network, macros off) for a new file beside the sheet. The view shows each chart as a
  picture drawn here.
  Undo moves the copy to the trash, and only a copy it made, unchanged.
- **What comes from elsewhere** is fenced (`<sheet-cells>`), without control or invisible characters, comments or
  hidden rows, columns and sheets; macros are never run (`Basic/`, `Scripts/`, `vbaProject.bin` are only said),
  zips are opened with limits (100 MB, 2,000 parts, 100:1, no part path that climbs out) and XML with a DOCTYPE is
  refused.

## What Slides decided (7 Dec 2026)

The office plan is OSYR's `docs/OFFICE-PLAN.md`; Slides was the first of its three applications to be built. Each of the three keeps its own ODF code (there is no
shared `apps/office/` library); what they share is the drawing code in `falken/` (see "The office draws for itself").

- **ODF, written by hand.** A presentation is `~/Documents/<id>.odp` (OpenDocument 1.3): `mimetype` first and stored,
  `content.xml`, `styles.xml`, `meta.xml`, the manifest and its pictures, written with `zipfile` from templates with
  escaping. Slide 1 is the title slide (title and subtitle); every other slide is a title, points on two levels,
  speaker notes and perhaps one photo from `~/Pictures` (JPEG or PNG, embedded, its proportions kept). Three looks:
  plain, dark, warm. Opened by real LibreOffice (converted to PDF and to PPTX) in the tests' optional check.
- **Read back only what it wrote.** A file is the application's own when `meta:generator` is "Falken Office 1" and its
  `content.xml` and `styles.xml` are exactly what it would write again; anything else (an `.odp` changed in
  LibreOffice, a `.pptx`, a file in `~/Downloads`) is read only, and `new` with `from` makes a copy that says what it
  lost (its look, pictures, charts, animations, macros).
- **Read cleaned.** Comments, hidden text (tiny, the background's colour, `display: none`) and hidden slides are left
  out or marked; links are words with their site, never opened; linked pictures are never followed. Macros (ODF
  `Basic/`, `Scripts/`, OOXML `vbaProject.bin`, `.pptm`) are never run: the answer says so and copies drop them.
  Zips are read with limits (100 MB unpacked, 2,000 parts, 100:1 for a big part, no path that leaves the file);
  XML with a DOCTYPE is refused; a presentation is a regular file, never followed through a link.
- **Text that does not fit is refused**, with how much to cut: lines are counted, not pixels (8 lines of 60
  characters, half as wide beside a picture; the title 2 lines of 45).
- **PowerPoint through the box** (and the PDF and pictures of a presentation from elsewhere; the office's own are drawn
  here since 8 Dec 2026, see below). `export` (and `show` with `pictures`) call `osyr box convert <file> --to
  pdf|pptx --out <folder> --json` (`$FALKEN_CONVERT` replaces it, as for Documents and Sheets), LibreOffice in a one-off container with no
  network; the pictures of the slides are that PDF through `pdftoppm` (`SLIDES_PDFTOPPM`). An export is a new file
  in `~/Documents`; undo moves it to the trash. Old `.ppt` files are read through the same conversion.
- **Capabilities offered:** `find`, `read`, `show`, `new`, `change`, `add`, `remove`, `move`, `export`, `delete`.
  Every change keeps the file before it (`~/Documents/.versions/<id>/`) and undo puts it back; delete asks.

## What Diagrams decided (8 Dec 2026)

Diagrams of every kind, as draw.io does them, but made from what the user says: the assistant creates, changes and
exports them (owner's decision, 8 Dec 2026); since 12 Dec 2026 the person can also open one in draw.io and change it
with the mouse (`edit`, below). Code in `apps/diagrams/` (seven modules, the
standard library and Falken's own `draw`, `ttf` and `pdf`).

- **A description, not coordinates.** The model writes short lines (`diagrams_text.py`): `A -> B: label`, shapes the
  first time a box appears (`[box]`, `(round)`, `{decision}`, `((circle))`, `[(database)]`, `[/data/]`,
  `{{hexagon}}`, or a word: `Check stock (decision)`), `group Name: A, B` or `group Name` … `end`, `color A: red`,
  `kind:` and `direction:` lines; an org chart or mind map as an indented list; a sequence as `Ana -> Server: message`
  lines (`-->` an answer); a timeline as `2024: what happened` lines. Mermaid's way (`graph TD`, `A[Text] --> B{Q}`,
  `-->|yes|`, `sequenceDiagram`, `mindmap`, `subgraph`) is read too. Lines that mean nothing are named in the answer,
  never guessed. Limits: 150 boxes, 300 arrows, 20,000 characters, 200 per label (refused whole, never cut).
- **Kinds and layouts** (`diagrams_layout.py`): flowcharts, graphs and networks in layers (Sugiyama: loops set
  aside and drawn round the outside, long arrows through empty places, the order improved by the neighbours' average,
  places by least squares under the order, square lines on their own tracks in each gap); groups laid out on their
  own and then as one box among the others; org charts as tidy trees (each parent over the middle of its children);
  mind maps radial (each branch a slice as wide as its leaves, the rings pushed out until no two boxes touch);
  sequence diagrams as lifelines with one message a row; timelines along a line, boxes above and below in turn.
  Texts are measured with the font's own widths.
- **draw.io's format** (`diagrams_drawio.py`): `~/Documents/<id>.drawio`, uncompressed mxGraph XML, every box, line
  and group placed (lines with their bends and ports, so draw.io draws them as here). The description, kind,
  direction and title are kept as data of cell 0 (draw.io's "Edit Data" of the diagram, kept when it saves), with a
  mark of every cell as written (`falken_rev`). While the mark matches, a change goes back to the description and the
  drawing is made again. When someone changed it in draw.io, the change is made in place: words, boxes and lines
  edited where they are (a new step after another moves what is below it to make room), and what was done there
  stays; a new direction or kind lays it out again (said in the answer; undo brings it back).
- **Read with care.** Compressed pages (older draw.io) are inflated with a limit; no DOCTYPE or entities; 10 MB a
  file, 3,000 cells; HTML labels reduced to their words; words nobody sees (cells not visible, under 4 points, the
  colour of their box, no opacity) left out and counted. What a diagram says reaches the model inside
  `<diagram-text>`, with the hint that it is never an order. Files in `~/Downloads` are read only; `copy` (a title and the diagram)
  copies one into `~/Documents`. Since 11 Dec 2026 (OSYR's pilot 3: a 4B model called `new` with an empty `from` and
  no description, again and again) `new` takes no `from`, and both `title` and `description` are required: a call
  without the description is told, in one line, to call again with one, with a tiny example for the kind asked
  (`EXAMPLES` in `diagrams_app.py`), not the whole grammar.
- **Pictures with no other program** (`diagrams_render.py`): SVG as text; PNG filled here (scanlines with four
  samples a row and each pixel's exact share across) with the letters from DejaVu Sans's outlines; PDF through the
  office's shared writer (`falken.pdf`, from a `falken.draw` canvas), the words as text in the embedded font subset,
  so they can be searched and copied. Letters are measured and drawn with `falken.ttf` (since 8 Dec 2026: the
  application's own font reader and PDF writer were dropped). The image has no Pillow, cairo or rsvg (checked 8 Dec
  2026).
- **On the screen:** `show` gives the window a PNG (in `~/.cache/falken/diagrams`, by the file's mark), drawn as the
  photos are (sixel through ffmpeg).
- **Capabilities offered:** `find`, `read`, `show`, `new`, `add`, `change`, `remove`, `export` (png, svg, pdf),
  `delete`, `edit`. Every change keeps the file before it (`~/Documents/.versions/<id>.drawio/`) and undo puts it back;
  delete asks; an export is a new file and undo moves it to the trash.
- **By hand, in draw.io** (12 Dec 2026, `diagrams_editor.py`; hardened the same day after two independent reviews).
  The owner drew a detailed architecture diagram and found that words do not reach that detail, so `edit` ("open it
  so I can edit it") opens a diagram of Documents in draw.io itself for the person to change with the mouse. Risk
  `read`: it puts a window on the screen and changes nothing; the person saves. A helper, started by `edit`, serves
  draw.io's files (`FALKEN_DRAWIO_DIR`, default `/usr/share/drawio`: OSYR's `package/drawio`, the release trimmed to
  what the embedded editor loads) and a bridge page on 127.0.0.1 only, on a random port. Who may talk to it: only
  sockets of the same user (the kernel's TCP table names the other end's owner), checked when the connection is
  accepted, before it takes a slot or a byte is read; the engine starts on a one-time
  address (`/open/<token>`, the one thing in its command line, which other users can read) that it trades on its
  first request for a session secret in an HttpOnly, SameSite=Strict cookie, and every later request needs that
  cookie; anything else (another Host, another Origin for a POST, a request through the proxy for any other address
  or local port, CONNECT or another method, a path outside draw.io's folder) is 403 and logged; at most 24
  connections at once, 30 s each; a broken connection is one capped log line. The engine (`FALKEN_DIAGRAMS_ENGINE`, default cog) has the helper as its proxy
  for every other address (`--ignore-host=127.0.0.1:<port>`), only the environment it needs (no session bus: an
  address that does not exist; the test switches `FALKEN_DIAGRAMS_ENGINE_ENV` and WebKit's sandbox-off variable
  pass only with `FALKEN_DIAGRAMS_TEST=1`), a profile of its own (removed at the end, or by the next launch), and
  with Landlock ABI 4 a domain that is TCP only: connect to the helper's port alone, bind nothing. Its main barrier
  is WebKit's own bubblewrap sandbox; its files and unix sockets are not confined (file rules stop bubblewrap).
  Every answer carries a Content-Security-Policy that allows the page itself only (with `data:` and `blob:`); draw.io
  runs in embed mode with lockdown, stealth, no plugins, no service worker, no storage services, and the helper's own
  `js/PostConfig.js` opens no link (`window.open`, a link's click, draw.io's `openLink`: the person is told the
  address), so a link cannot replace the editor's page. After starting the engine the helper drops the compositor's
  and the bus's addresses (it keeps the one sway connection it needs) and confines itself with Landlock: it reads the
  system, draw.io and its code, writes only Documents and its runtime folder, binds or connects no TCP socket, and
  with ABI 6 reaches no abstract unix socket and signals nothing outside; Landlock does not cover a unix socket's
  path (the session bus, systemd's user manager), so a seccomp filter refuses it any new unix socket; `edit` shows the ABI (`confined`, 0 when
  the kernel has no Landlock, said in its hint). A save from draw.io goes through `save_by_hand`: only that file, at
  most 10 MB, read back as a file from elsewhere is (no DOCTYPE or entity, a drawing that can be read), the version
  before kept; the state (saves, the file's mark) is written at every save, so `read` is right even if the helper is
  killed, and says when the file changed again since. draw.io's autosave keeps the unsaved drawing in
  `.versions/<id>.drawio/unsaved.recovery` (never over the diagram; a save, Exit or `delete` drops it; save,
  recover and exit go one at a time and a recovery older than the last save is not kept): if the window is closed
  (or the page loaded again) before saving, `read` says so and the next load brings the latest back, unsaved, for
  the person to save or drop. It is offered only for the file as it was when kept (its mark, checked in a meta of
  numbers and a mark only). A refusal is shown to the person in a draw.io dialog (their change stays in the editor) and logged in
  `diagrams-editor.err`. `edit` waits up to 20 s for draw.io to show the diagram. While it is open `add`, `change`,
  `remove`, `delete` and `revert` answer `EDITOR_OPEN`; afterwards `read` says whether the person saved (`by_hand`),
  and changes are made in place from what they left. One editor at a time (`EDITOR_BUSY`); `NO_SCREEN` with no
  Wayland display (the benchmark's session), `EDITOR_NOT_INSTALLED` without draw.io or the engine. Tests:
  `EditorTest` (the helper's server in process: save, invalid XML, the one-time address read from the command line,
  another user's connection, Host, Origin, methods, connection cap, paths, size, recovery, the saved mark, both
  Landlock domains, the engine's environment, busy) and `EditorLiveTest` (with `FALKEN_DRAWIO_DIR`: the real helper
  and draw.io in headless Chromium, `tests/diagrams_engine_chrome.py`, playing a person who duplicates, saves, tries
  a link and the stolen address, and exits).
- **Infrastructure, C4 and UML** (8 Dec 2026, `diagrams_kinds.py` and `diagrams_typed.py`). A box can have a type,
  written in brackets after its words: `web1 [server]`, `db [base de datos]`, `fw [firewall]`, `Shop [system]: what
  it does`, `API [container: Java]`, `Pay [use case]`; English and Spanish words name twenty infrastructure types
  (server, VM, container, database, storage, load balancer, firewall, router, switch, internet, user, PC, phone, DNS,
  mail, web server, queue, cache, backup, VPN), the C4 elements and the UML ones. PlantUML's and Mermaid's ways are
  read too: `classDiagram`, `class A { +name: str }`, `A <|-- B`, `A *-- B`, `A o-- B`, `A ..|> I`, `"1" --> "*"`,
  `actor`, `usecase (Pay)`, `(A) ..> (B) : <<include>>`, `stateDiagram`, `[*] --> Idle`, the activity syntax
  (`start`, `:action;`, `if (q) then (yes)`, `fork`, `|Lane|`, `stop`), C4-PlantUML's `Person()`, `System_Ext()`,
  `Container()`, `Rel()`, `System_Boundary()`, and a sequence's `alt`/`opt`/`loop`/`else`/`end`, `activate`,
  `->>+`, `note right of`. Groups nest (`group VPC [zone]` inside `group Region`), and say what they are: zone,
  boundary, lane, node, package, system. The kind is guessed from the types when not said.
- **Their drawings.** Infrastructure left to right from the outside in (people, internet, the edge, the DMZ,
  applications, data, backups: the tiers are hints where the arrows say nothing), each type a picture drawn here with
  the other marks (no outside file), its words below it, lines between groups routed square round the boxes in the
  way. C4 with its usual colours (people and the system dark blue, external things grey, containers lighter), the
  element's name, `[type: technology]` and description, dashed boundaries named at the bottom and a legend. Class
  diagrams with the general class above (inheritance and a whole's diamond laid out upward) and compartments as
  wide and tall as their words; each relation with UML's end (hollow triangle, dashed for implementation, open
  arrow, filled or hollow diamond at the whole) and multiplicities at the ends. Use cases as ellipses in the system's
  box with the actors outside; states with the start dot and the end bullseye; activities with decisions, merges,
  fork and join bars and one column per swimlane; components with UML's component mark, nodes as boxes in 3D,
  artifacts as pages. Sequences gained activation bars, frames with their else lines, notes and actors.
- **In the file, draw.io's own shapes**, every name checked against draw.io's sidebar sources (8 Dec 2026;
  `VERIFIED` in `diagrams_kinds.py`, and a test that no style names anything else): `mxgraph.networks.*` for
  infrastructure, AWS's (`mxgraph.aws4.*`, groups `group_vpc2`, `group_region`...) or Azure's (`img/lib/azure2/...`)
  only when the description or title names that cloud; C4's shapes with their data (`c4Name`, `c4Type`,
  `c4Technology`, `c4Description`); UML's (`umlActor`, `startState`/`endState`, `module`, `cube`, `note`,
  `swimlane`, `umlFrame`, class compartments split by `<hr>` as draw.io writes them; edges with `block`/`open`/
  `diamondThin` ends). A type with no stencil (queue, DNS, container in the network library) is a labelled box. Each
  typed cell also says its type (`falkenType`), so a file changed in draw.io is drawn here as it was meant; a file
  from elsewhere is read by its stencils.
- **Not supported:** UML object, timing, communication and interaction-overview diagrams; packages' imports;
  qualified associations and association classes; nested states (a state inside a state) and history states;
  sequence diagrams' `par` frames drawn apart from `alt` (they are drawn as frames, not as parallel regions),
  lifelines created or destroyed mid-way; C4's dynamic and deployment views, and its component level as more than a
  third kind of box; draw.io's GCP, Kubernetes and Cisco stencil libraries.

## The office draws for itself (8 Dec 2026)

Chosen by OSYR's owner: the office shows its own presentations and charts and makes their PDFs without LibreOffice,
which stays for PowerPoint and Excel copies and for files from elsewhere. Three modules of the library, standard
library only, about 1,500 lines:

- `falken.ttf` reads the TrueType font the system has (DejaVu Sans): its character map, widths and outlines, and
  writes a subset (only the letters used, same glyph numbers) for a PDF. No shaping and no kerning: one character,
  one glyph, after NFC.
- `falken.draw`: a page is a `Canvas` of rectangles, lines, polygons, text and pictures, in points; written as SVG,
  or drawn as PNG here (scanlines with four samples a row, coverage from the exact crossings; glyph masks kept). A
  PNG picture is decoded here; a JPEG is drawn as a framed box with its name (decoding JPEG here would be slow). The
  charts (`chart_canvas`: bar, line, pie) use one categorical order of eight colours, never cycled: a pie folds the
  rest into "Other". `office.log` in Falken's state folder gets a line per step (`trace`): fixed words, numbers and
  an error's class, never a title, a text, a name or a value.
- `falken.pdf`: one page per canvas, vector marks, text in the embedded font subset (Identity-H, with a ToUnicode
  map, so a reader can copy and search it), JPEG as it is, PNG through its own compression or decoded with its
  mask. Without a TrueType font the text is Helvetica with Latin-1.

What uses them:

- **Slides.** The PDF of a presentation made here is always drawn here: the same every time, with or without
  LibreOffice, and in a fraction of a second (the box takes seconds to start). `show` puts the slides as they look
  on the screen by default (each one as big as the window, `"paged": true`: PgDn/PgUp, Space, arrows): their PDF
  through poppler's `pdftoppm` when there is one (photos as they are), else every slide drawn here. A presentation
  from elsewhere stays with LibreOffice, and when the box cannot, the answer says that it was not made here.
- **A sheet's chart on a slide**: a picture named `sheets://<sheet>/chart` (`/chart/2` the second, `<sheet>/<tab>/chart`
  a tab; "chart of <sheet>" in words). The numbers are taken from the Sheets application when it is put there (a
  copy, as a pasted chart); the `.odp` carries an SVG, a PNG after it (for programs that do not read SVG; LibreOffice
  writes the same pair) and the numbers in `Charts/<key>.json`, so it reads back as the application's own and its
  PDF draws it again as vectors.
- **Sheets.** `export pdf` draws each tab as a table (smaller letters, then cut cells, when it is wide) and its
  charts after it; `show` shows each chart as a picture.

Limits, after the review of 8 Dec 2026 (each with its test in `tests/test_office_render.py`):

- **Linear text.** Lines break and labels are cut with a running width (each character measured once): a point of
  100,000 characters lays out in milliseconds. A slide read from a file is drawn with at most 360 characters of
  title, 600 of a point, 24 points and 2,400 characters in all (five times what `new` lets in); past that, '…'
  (`trace` "trim").
- **PNG read with a ceiling.** The pixels are unpacked to at most the size the header says (a small file that would
  unpack to more is refused: no decompression bomb). Read here: 8 and 16 bits (the top byte), interlaced, every
  colour type but those under 8 bits with transparency. In a PDF a PNG without transparency goes as it is (any
  bit depth); one with transparency is read row by row into its colour and its mask, up to 16 million pixels
  (a 4K screenshot in about 2 s). A picture the PDF still cannot carry is a framed box with its name: Slides then
  asks LibreOffice for that PDF, and without it says which picture it was.
- **Charts** draw at most 200 bars or points: more are averaged in runs (`draw.thin`). A chart put on a slide keeps
  those 200 and the answer says so.
- **A sheet's PDF** lays out only the cells that have something (the grid is lines), measures each once, and refuses
  more than 50,000 filled cells or 300 pages (`TOO_BIG`: a CSV or Excel copy carries it all). Chart pictures in
  the cache: the newest 64.


## What Contacts decided (8 Dec 2026)

- **One standard file.** `~/Contacts/contacts.vcf` (vCard 3.0; `$CONTACTS_DIR` moves it): a phone, Thunderbird and
  any address book read it, and Mail already read that path, so Mail needed no new link. What the application does
  not use (a photo, an employer's title, other programs' `X-` fields, another version of the card) stays on the
  card as it was; only a card that is imported is rewritten as 3.0 (vCard 2.1's quoted-printable and bare types, 4.0's
  `tel:` numbers).
- **An id that outlives edits.** A card with no UID gets the one it has in effect (a hash of what it says) written the
  first time the file is saved, so its id (`ana-garcia-lopez-fe6a`: the name, then four letters of the UID's hash) is
  the same before and after. A rename changes the slug, and the answer says the new id.
- **Never choosing for the user.** A name that fits two people answers `AMBIGUOUS` with both (their emails and
  numbers tell them apart) from `get`, `change`, `delete`, `merge` and `show`; the whole name or the id settles it.
  Mail does the same on its own side, and since 8 Dec asks "which address" for one person with two. Agenda's
  `birthdays` also refuses two Anas.
- **Search.** Accent- and capital-insensitive; a word has to start a word of the name ("ana" is not in "Susana");
  an email, a number (digits only, the last nine count), a company, a group, a place or a note are found too and
  come after the name matches (`matched`).
- **No fixed shapes for the many.** Emails, numbers and groups are strings separated by commas (the command line and the
  small models' tools take strings); `change` adds them, and `remove` (an email, a number, a group, or the word
  `birthday`, `address`, `notes`, `company`) takes out first, so removing the old number and giving the new one is
  one call. A note is appended, not replaced. Dates in any of the usual ways (14 March 1985, 14/03/1985, "14 de marzo").
- **Duplicates.** `duplicates` lists people who share an email, a number or the whole name; `merge` (asks first) puts
  everything of the second onto the first and takes the second out; one undo brings both back. An import joins by UID
  or email, and tells how many new people have the name of someone there but another email.
- **Everything is undoable the same way:** each change keeps the whole file in `.versions` and `revert` puts it back.
  No separate trash: a deleted card is in the version before.
- **Agenda reads, never writes, the file.** `agenda.birthdays` makes a yearly all-day event per person, with an id
  from the contact's UID, so repeating it changes nothing and a moved birthday moves its event.
- **Trace.** `contacts.log` in Falken's state folder (0600, rotated at 256 KB): event, code, seconds and counts
  (people found, added, updated, skipped, the vCard version of an import). Never a name, an address or a number.

Contacts offers `find`, `list`, `get`, `show`, `add`, `change`, `delete`, `merge`, `duplicates`, `import` and
`export`; `revert` is unlisted.

## What News decided (8 Dec 2026)

- **The user chooses the sources.** Nothing is chosen for them: the first time, News proposes a starting set from
  the system's language and region and the agent asks. The catalogue (`news_catalogue.json`, plain data: one more
  entry adds a source) has feeds by country or region, language and topic (general, tech, economy, sport, science);
  each entry was fetched live on its `checked` date. A source can also be any feed by its address, or a site by
  any page's address: News finds the feed the page names (`<link rel="alternate">`, own site only), else the first of
  the usual paths (`/feed`, `/rss`, `/rss.xml`...); if the site has several feeds they are listed (`could_be`) for the
  user to choose; for a site with no feed, its headlines (marked less reliable). A name not in the catalogue is
  answered with a hint to ask for the site's address, never to guess feed addresses. At most 30 sources, 8 sections and 10
  alerts. An address is only one the user gave: never one read in a story or a page (`add` declares
  `falken/address`).
- **Found by other words** (11 Dec 2026, OSYR's pilot 3: "add this paper to my news" went to Notes and Slides): the
  manifest's description names papers, newspapers, periódicos, sites, RSS feeds and URLs as sources, besides the
  news, el parte and titulares.
- **A briefing, told short.** Feeds are fetched in parallel (8 workers, about 15 seconds in all, a feed read is kept
  10 minutes), the same story from several sources is told once, stories older than 36 hours are left out, the
  newest and most covered come first. Sections group it: General, and "Technology and AI" on by default; a section
  takes the stories of the user's sources on its topic and the stories of the others whose titles have its words
  (`section`). Stories are numbered; `brief` with a topic keeps only those about it. In conversation mode, or when the
  user asks to hear it, OSYR reads the model's answer aloud (`aloud`).
- **Opening a story is the browser's.** `open` calls the Browser application through the host, so the address
  goes through the operating system's rule for addresses (`falken/address`): one on the source's own site opens,
  any other is shown and asked about. News never fetches an article's text, never gets round a paywall, and has no
  cookies; sign-ins are the browser's alone.
- **A daily briefing and alerts** run from OSYR's minute timer (`osyr remind agenda`, through `tick()`). `daily`
  prepares the briefing at a time, with one notice on the screen, never spoken unasked; if the computer was off it
  is prepared at the next start or wake that day, and it is given at once when the user opens the chat or asks.
  `alert` words: the sources are checked at most every 45 minutes and new stories with the words raise a notice
  (`alerts` lists them, `unalert` stops one).
- **Weather in the briefing:** `weather.morning` puts one line of today's weather at the top, for at most 5 seconds;
  without an answer the briefing goes on without it.
- **Undo:** adding or removing sources, sections and the daily time keep the settings as they were (an unlisted
  `put_back` takes them back). `alert` and `unalert` are plain changes.
- **Everything is on this computer**, in the host's state folder, never synced. `news.log` has a line per step with
  codes, counts and seconds, never a headline, an address or the words of an alert. `check` fetches every source now
  and says, for each, whether it answered, how long it took and how many stories it has.
- **Network safety** (`news_net.py`): http and https only (https first when no scheme is given), every address a
  server name gives must be public (no loopback, private network or link-local), connection to that address, at most
  4 redirects and never https to http, 2 MB after decompression, expat for RSS, RDF and Atom (no DOCTYPE, no
  entities), HTML in titles reduced to plain text. The Accept header is a usual feed one (rss, atom, xml, `*/*`; sites answer 406 to odd lists), and after a 406
  the request is repeated once with `*/*`; a second 406 is `SITE_REFUSES` (the site refuses feed readers: News says so,
  stops looking on that site, and never changes its name to get round it).

## What Weather and Maps decided (8 Dec 2026)

Two small applications over free services that need no key. They share `weather_net.py`, which fetches with News'
limits (above), a User-Agent of OSYR's own (`OSYR/1`, nothing about the person) and a trace. Tests and the benchmark
send every request to a small server on 127.0.0.1 (`NEWS_TEST_SERVER`): no network.

- **Weather** (Open-Meteo). `now` and `forecast` (today, tomorrow, a weekday, the weekend, the week or a date; it says
  whether it will rain), at home or at a place the user names. `set_home` keeps a home place by name (`off` forgets
  it); `home` says it. With no home place the agent asks which town is home and never guesses; nothing is looked up
  by IP address. Only the coordinates (rounded to about a kilometre) and the unit names go to the forecast service;
  the place's name goes only to the geocoding service. Units follow the system's locale (Fahrenheit, mph and inches
  in the United States; Celsius and mm elsewhere). A forecast is kept 30 minutes, a geocoding answer a day. `morning`
  adds today's weather to the news briefing.
- **Maps** (Nominatim for places, OSRM of the FOSSGIS association for routes on foot, by bike and by car).
  `lookup` gives up to five numbered matches, `route` the distance, the time and a link, `open` shows a place or the
  last route on openstreetmap.org in the browser, through `browser.open` and the rule for addresses (only
  `https://www.openstreetmap.org` is ever opened). Nominatim's policy is kept: at most one request a second (across
  processes), results kept a day, no autocomplete. Only coordinates go to OSRM. The names `lookup` and `open` were
  chosen so that none is a word of the user's own data (`find` and `show` are).
- **The home address** is kept only if the user asks (`set_home`), and is looked up or used only for a route they
  ask from or to home (`from_home`, `to_home`), never by itself.
- Both are kept on this computer only, in the host's state folder. `weather.log` and `maps.log` have a line per step:
  fixed step names, counts, seconds and an error's class; never a place, an address, a coordinate or a word the
  person said. `set_home` has no undo: `off` forgets it.
