# Nord Glass: the owner's redesign (Stitch mockups, 2026-12-30)

Source: the owner's Stitch export `stitch_glassy_nord_dap_interface_mockup/` (17 screens at 390 × 884 CSS px, plus
`nord_glass_rs2ii_design_system.md`). It is not in the repo. These notes cover what the player takes from it and
where it deliberately differs.

## Round 1: the design system (player 145c0d23, image f5b2a7fa)

- **Colours.** System › Theme colour gets a third choice, **Nord** (`theme=2`), beside Dark and Light. Every colour
  is Nord's, with these exceptions, each needed to pass the palette test (`test_palette_comfort`: body text 7–15:1,
  everything else ≥ 4.5:1 on every surface):
  - Pressed `404858`, not Nord's `434C5E`: Frost text on it was 4.31:1.
  - Error red `EBA5AB`, not `BF616A`: Nord's red is 3.05:1 on the page.
  - Secondary text `C0C8D6`, not the design's `D8DEE9`: the mockups render secondary text dimmer than titles, and
    `D8DEE9` is barely different from `ECEFF4`.
  - The cover backdrop on Playing stays at most 68 bright, so Frost and the red keep 4.5:1 over any cover.
- **Shapes and surfaces, in every theme:**
  - Keys and cards have a 20 px radius; menus and dialogs 24 px.
  - The status bar is a pill on the right, as wide as its text.
  - The nav bar is a dock, 8 px off the side edges, with a 24 px radius. The current page is a filled accent pill
    with dark text.
  - Switches have a dark knob on the accent fill when on, and a light knob when off.
- **Kept on purpose:**
  - **Touch targets stay 72 px** (7 mm at 263 ppi), the audit's rule. The mockup's 44 CSS px scaled to this screen
    is about 54 px.
  - **Text sizes stay System › Text size's.**
  - **No live blur.** Frosted glass (`backdrop-blur`) over a moving page costs a blur per frame on this SoC. Over
    the mockups' near-flat backdrop it reads as an opaque card a step lighter than the page, which is what Nord
    draws. Playing keeps its once-per-cover blurred backdrop.
- **Font: Source Code Pro** (Regular for body text, Semibold for titles), downloaded on 2026-12-30 from Adobe's
  repository (`adobe-fonts/source-code-pro`, branch `release`, `TTF/`), OFL in `player/fonts/OFL-SourceCodePro.txt`.
  It replaces Inter in every theme. It has every character the player's strings use except ♡ (the empty favourite
  heart), which comes from the stock fallback font. CJK, Hangul and Thai still come from the stock fonts.
  What the switch needed (player a93b19b9):
  - **No kerning for a monospaced font.** LVGL's TTF reader (stb_truetype) walks the GPOS table for every pair of
    characters. On Source Code Pro's table that took 17 s at start, headless (`libwait` 17 527 ms; Inter: 70 ms;
    Source Code Pro without GPOS: 69 ms). A font whose `i` and `W` are equally wide gets no kerning, which is a no-op
    for it anyway.
  - **Text about 16 % wider than Inter.** A one-line caption that doesn't fit (dock word, shortcut tile) is set up
    to 2 px tighter before LVGL cuts it to "…". So "Sleep timer" fits its tile and French "Bibliothèque" fits the
    dock at Big. At Big, dropdown options use the small size (23 px): a 28 px monospaced line holds 24 characters,
    and "S/PDIF via USB-C, ≤ 192 kHz" has 27.
  - Text lines are 22 / 27 / 37 px at Default (Inter: 21 / 26 / 36) and 28 / 35 / 47 px at Big.

## Round 2: Nord only (player a93b19b9, image 58214fc9)

On the owner's request, Nord is the only theme and Source Code Pro the only UI font.
- **Removed:** Dark (graphite and orange), Light (paper), and System › Theme colour. Stock has Theme colour
  (Dark / Light, stock key `color`); the CFW drops it deliberately (`rs2ii-stock-vs-cfw.md`). A state file's old
  `theme=` value is ignored.
- **Palette as named constants:** `C_BG` … `C_INFO` in `rs2player.c`; `test_palette_comfort` reads them. The
  lyrics colours are Frost / White / Grey / Yellow (stock's four slots,
  renamed in all 12 languages).
- **Play button pressed:** Nord's deeper Frost `81A1C1`. The round-1 build still pressed to Dark's orange
  `D9531B`. LVGL's own darkening of pressed buttons is off on it, which would leave the dark icon at 3.5:1;
  without it the icon is 4.7:1.

## Round 3: shortcut captions, the EQ page (player 8e9a156a, image b8fea301)

- **Shortcut captions broke mid-word** on the DAP at Medium and Big ("Equalize / r", "Crossfad / e"): a caption wraps
  in a 103 px column, and a monospaced word wider than that is split by LVGL. Now:
  - The columns are 110 px: the tile grid is 8 px off the screen's sides, not the panel's 16.
  - Each caption's longest word is set up to 2 px tighter if that makes it fit (`set_caption`).
  - A word that still doesn't fit puts the caption on one line, cut with "…". LVGL's "…" mode isn't used on a
    wrapping label: it cuts against the old height before the label grows ("Sleep t…" after "90 min").
  - The UI audit gained two rules: no word of a wrapping label is wider than the label ("word broken"), and no
    label is shorter than one line of its font ("text clipped"). The Big-text sweep now covers the shortcut panel
    in every language.
  - The EQ page's chips (tabs, halves, styles) are one line: the name up to 2 px tighter, else cut with "…" (French
    "Personnalisé" at Big). They are fitted again after a live text-size change.
- **EQ page as the mockup** (`settings_eq_peq`). UI only: the settings and `eq_apply` / `peq_apply` are unchanged.
  - Tabs: 10-band EQ / Parametric EQ.
  - A glass card with the Equalizer switch, "Style: …", the band curve and the nine stock styles as chips.
  - A card with the bands in two halves (31–500 Hz / 1k–16k Hz). Each band shows its name and dB (Frost when not
    flat) over − / slider / +, one dB a step.
  - Parametric EQ: the same cards for the PEQ switch, band and type, and the four values with − / + steps (0.5 dB,
    Q 0.05, about 7 % in Hz). A last card holds Save, Load and Import AutoEQ.
  - Kept against the mockup: 72 px touch areas. Chips and − / + are drawn at 48 px, with 24 px between their touch
    areas.

## Round 4: Output, Music mode, Play, System (player d52a7c90, image 11ec39eb)

UI only: every setting key, default and hardware call is unchanged (`eng_set_output`, `hw_enum_set`,
`hw_filter_set`, the line-out question).

- **Output** (`settings_output`): three cards of chips: Audio device (Analog / S/PDIF / USB Out), Analog output,
  Gain. The card head shows the full name of the current choice ("3.5 mm headphone"). A tap on the chosen chip does
  nothing (no second line-out question), and the question's Cancel puts the old port back.
- **Music mode** (`settings_music_mode`): NOS and the Darwin filter chips (two columns) in one card. The library
  tabs are a two-column grid of check chips with "n / 7" in the card head. A last card holds the library line and
  Rescan.
- **Play** (`settings_play`): sub-tabs Playback / Vol & DSD / Lyrics. **System** (`settings_system`): Hardware /
  Display / Shortcuts / Device. One pane is shown; the one picked stays across a rebuild (text size, language).
  The shortcut tile Balance opens Play > Vol & DSD.
- **Setting rows:** a dropdown is the whole row: the name, its value in Frost and a chevron. Settings are listed
  in cards with 1 px lines between rows.
- **Sizes:** chips are 72 px tall, 8 px apart, not drawn at 48 px with 24 px between touch areas as round 3 says.
  Card padding is 12 px (was 16), so long words fit beside a switch at Big text. A switch row's name may be set up
  to 2 px tighter (as the shortcut captions). Sub-tabs fall to two rows when a translation doesn't fit on one.
- **Fixed:** the library tab count was one short when the page was built.
- **Audit:** the contrast rule skips a label with under half a line in view (cut by a scrolled list's edge): its
  ring is mostly what lies past the edge. It is checked where the list shows it whole.
- The image also removes a leftover player update (`/usr/data/rs2player.override`) on the first boot after a flash
  from Settings (from image 25f3ede2).
- **Kept against the mockup:**
  - Four port chips, not three: the DAP has 3.5 mm headphone and line out, 4.4 mm balanced and balanced line out.
  - No "320 mW" on Gain, no subtitle under NOS.
  - The filter names come from the device's filter list, not the mockup's four.

## Round 5: the library screens (player f24ca36d, image a4c1dc8f)

UI only: the library scan, sort orders, queues and covers' cache are unchanged.

- **Header** (Library and Settings): a round glass back key (56 px drawn, 72 px to touch), the level's name, and a
  line under it: a count ("7 albums"), the card and format of an album ("TF1 · FLAC"), the path of a folder
  ("TF1/Music/Jazz"). The back key no longer carries the parent's name.
- **Library**: glass tiles with an icon, the name and a count. Files spans the row (its line: the cards in, "TF1 /
  TF2"), the other sections are two a row. The header gives the track count. It is refreshed after every scan.
- **Lists** are one glass card, rows 1 px apart. Each row ends in a mark: `>` opens, a play mark plays, and the
  playing track's row is lit Frost. The mark moves with the track.
- **Albums**: glass tiles, two a row, the cover 10 px in, then the name, the artist in Frost, and the format with
  the newest file's date ("FLAC · 2026-12-28"). The grid's prefetch decodes covers at the size the tiles ask for.
- **Album**: a card with the cover, the full name (wrapped, never cut), the artist in Frost, "4 tracks · FLAC", and
  Play all (from the first track) and Shuffle (shuffle mode, a random track). Track rows give the number, the title
  and "Added 2026-12-30", plus the artist where it isn't the album's.
- **Artists**: the initial in a circle, "2 albums · 18 tracks". **Genres**: text tiles, "N tracks" and "N albums".
- **Songs**: the album cover per row, "artist · format". Shuffle all, Favorites and Most played stay the first
  three rows of the same card.
- **Files**: a card row gives "46.0 GB free of 53.8 GB". The folder header shows the folder's path from its card.
- **Letter index**: a glass pill as tall as the list; the rows end 8 px before it.
- **Audit:** a name that must not be cut (`USER_2`) may wrap onto a second line. It is still checked for a word
  split in two. The contrast ring of a label cut by a scrolled list is sampled only on the sides where the label
  shows: past the cut is the header. This fixes the size-2 sweep's "Custom" failure under load (17 px of it in view;
  round 4's half-line rule covered only 10-14 px).
- **Not in the CFW** (the library has no data for it): sample rate / bit depth, track lengths, years, Recently
  played, Scan TF, Queue, a TF1 / TF2 switch, genre icons. Songs' three shortcuts are rows, not a separate card.

## Round 6: Playing and the album page (player 187a466e, image 9b384122)

UI only: playback, the play modes themselves, lyrics parsing and the library are unchanged.

- **Format line** (the owner's fix: one line ran off the screen, "FLAC 16/44.1 kHz · out 32-bit · NOS · EQ ·
  MSEB"): now two centred lines in a glass pill. The first is the file ("FLAC 24/96 kHz", "DSF DSD64"), the second
  the way out ("out 32-bit · NOS · EQ · MSEB", "DoP 176.4 kHz", "PCM 352.8 kHz · out 32-bit"). The longest fits on
  one line at Big text.
- **Tabs over the art**: Record / Cassette (the System > Display > Playing screen setting), Lyrics (Play > Lyrics >
  Show lyrics), Album (opens the track's album page, as the old list key did). The chosen style is lit Frost, and
  Lyrics too while it is on. Switching the style rebuilds the screen and stays on Playing. The Settings switch
  follows the Lyrics tab.
- **Lyrics** show in the art's place, in a box of the art's size: the art no longer shrinks to 200 / 256 to make
  room under it. With the tabs on the page there was not room for both at Big text.
- **Art**: the sleeve is 48 % of the width (was 60 %), the cassette 360 px wide (was 432), to fit the tabs. At Big
  text the cassette's album name uses the medium font, and its artist line is left out (taller than the band; the
  artist shows under the title anyway).
- **Title, artist line**: centred. The heart is always ♥ (U+2665), grey when off, red when on. Source Code Pro has
  no outline heart (U+2661): since the font change it drew the missing-glyph box.
- **Play mode**: two keys, shuffle (on / off) left of previous and repeat (off / all / one) right of next, lit Frost
  when on. Stock's `iv_play_mode` is one key stepping through the same four modes. The CFW deliberately differs
  here to follow the mockup. The shortcut panel's mode tile still steps through all four. The play key is 80 px (was
  96), the mockup's size.
- **Album page**: under the card, "Songs" and the track range ("01–04"). The playing track's end mark is a Frost
  badge.
- **Audit**: a label with its own opaque fill (the badge) is checked against that fill, not the ring around it.
- **Checks**: 19 mutants, all killed (round 6 list in `out/mut6.py`).
- **Not in the CFW**: Vinyl is named Record (the setting's name), the Queue button (no queue view), the album's
  year and length, track lengths, "Added Nov 04" dates (dates stay 2026-12-30: no month names to translate), a
  "Playing" word in the badge (the badge has the speaker glyph).

## Round 8: Playing, the record only (player 834f0f74, image dc12925c)

The owner's review of round 6 on the DAP. UI only.

- **Cassette removed** (its drawing, its tick, the `cass` script command, System > Display > Playing screen and its
  two strings). A state file's old `np_style=` is ignored. The record is the only Playing screen.
- **No tabs over the art.** The album page opens from a key left of the title (the list glyph; stock: more > Album),
  balancing the heart on the right. Lyrics are switched in Settings > Play > Lyrics, as before round 6. Language is
  now the only setting that rebuilds the UI.
- **Sleeve back to 60 %** of the width (288 px; record 270, label 97): the tabs' room is free again.
- **Format lines**: the same two centred lines, with no pill around them.
- **Heart**: drawn 1.6 x 1.2 (LVGL transform) inside its touch target: 28 px wide, was 20. The glyph is 20 x 24 px in
  every font, so a bigger font did not widen it.
- **Checks**: 6 mutants, all killed (`out/mut8.py`).

## Round 9: the PRAXIS boot logo, Big text checked (player d24027cd, image 160d475c)

- **Boot logo: PRAXIS** (the owner's `boot_praxis` mockup) replaces Eval. `upt/bootlogo.py` draws it at 3x and scales
  it by 480/390 (the mockup's 390 CSS px width to the panel's 480). It is rendered in Source Code Pro, so Inter Display
  and JetBrains Mono are gone from `player/fonts`. The build stamp's version is read from the player binary
  (`bootart.version`). The format is stock's BMP as before.
  It differs from the mockup on purpose in these ways:
  - The splash is a still picture, so the progress bar is drawn full with its "Darwin III DAC ready 100%" line, and
    the ring's pulse is frozen at 0.6 opacity.
  - The glass is opaque (no live blur, as in the UI).
  - Secondary text is `C0C8D6`, the UI's colour.
- **Big text, checked on every Settings, library, Playing and EQ screen** (`out/*_preview.py` with `audit`). Three
  faults were found and fixed:
  - **A setting's name that wraps lost its second line.** "Auto power-off when idle" showed as "Auto power-off when",
    and "ReplayGain (PCM, never clips)" as "ReplayGain (PCM, never". The cause is in LVGL 9.2: a content-sized label
    measures its height with `max_width` taken raw (`lv_label.c`, `LV_EVENT_GET_SELF_SIZE`). A `lv_pct(100)`
    max width is an encoded value, not pixels, so the label got one line of height. The name now has a pixel max
    width (`CARD_W`), as the value beside it already had.
  - **Pill text ran into the round ends.** "Playback", "Vol & DSD" and "4.4 mm BAL LO" had 4 px of padding. Every
    chip now has 12 px (`PILL_PAD`, the mockup's `px-md`), and the tab fit counts it. As a result, System's four
    tabs are 2 x 2 at every size; at Default they were one tight row.
  - **The check mark touched "Album Artist".** The mark's box is now the glyph's own width, with 8 px before it
    (`PILL_GAP`), so the name still fits at Big.
  - **Found by the extra padding:** a name exactly as wide as its chip was broken at its space by LVGL and cut with
    "…" (Korean "바로 가기", System's Shortcuts tab, at Big). `set_text_fit` and `names_fit` now leave a pixel
    to spare.
- **The audit checks these now:**
  - every line of a wrapped label is inside its box;
  - a pill's text is at least 12 px from its ends and 8 px from a mark beside it.

  `test_settings_pages_whole_at_every_text_size` runs Settings > Play, System, Music mode and Output at Default and
  Big through it.
- **Not changed, for the owner to decide:** page titles use the same size as row names. The mockup sets titles a step
  larger (headline 20 CSS px over body 13–15).
- **Checks:** player mutants 6 of 6 killed (`out/mut9.py`), boot logo mutants 7 of 7 killed (`out/mutlogo.py`).

## Round 10: the PRAXIS icon set, Genres tiles, the logo's bottom lines dropped (player a473fb82, image cce282c6)

- **Icons: the PRAXIS CFW set** (the owner's `praxis_cfw_icon_set` mockup: 64 icons, 24 x 24, 1.75 strokes).
  - `player/icons.py` holds the mockup's SVGs. At build time it draws them with Pillow (8x supersampled) into
    LVGL bitmap fonts, 4 bpp, glyph U+E000 + the icon's index: `out/icons.c` and `out/icons.h` (`PX_*` strings,
    `PX_I_*` indices).
  - The three text fonts fall back to them: `f_s` to 20 px, `f_m` to 24 px, `f_l` to 30 px (the mockup's
    24 CSS px). So a `PX_*` string works in any label. `px_glyph_dsc` centres the glyph in the line of the text font
    it sits in, at every text size.
  - The icons take the label's colour: the set's Mono variant, as the other screen mockups use one colour per icon.
    Two colours are used on the Genres tiles only.
  - Swapped: navigation, library sections, list rows (song, folder, album, card TF1 / TF2, playlist, favorites),
    the end marks (play, playing), transport and play mode, the album key, MSEB's settings key, and the panel tiles
    (NOS, MSEB, EQ, Output, Filter, Sleep, Balance, Gapless, brightness).
  - Kept from LVGL's Montserrat (the set has no icon for them): back / open arrows, the check mark, the sort arrows,
    trash, warning, charging, MSEB reset, Screen off, Format, and the panel's Gain value and FADE text.
  - The Genres section's icon is the set's "Other" (#); the set has no Genres icon.
- **Genres tiles: the owner's `genres` mockup.** Each tile shows:
  - on the top row, the genre's icon (28 CSS px: `px_genre_34`) and the track count on the right;
  - below, the name and the date of the newest track.

  The icon is two-tone: the base in the text colour, the accent in the genre's colour. Both are painted into the
  tile's canvas, so a tile has no extra objects. The icon is chosen from the name (`genre_icon`): lower-case letters
  and digits, the whole name or the longest key of 4+ letters inside it ("Death Metal" is Metal, "Indie Pop" is
  Indie, "Drum & Bass" is D&B). Anything else gets Other (#).
  - **Colours:** the mockup's for its 24 genres. The set's other 8 (Soul / R&B, Techno, House, Podcast, Doom, Punk,
    Funk, Other) get Nord Aurora / Frost colours, which is the CFW's choice.
  - **The date is `2026-12-28`, not the mockup's "Dec 28".** It reads the same in every language, and it matches the
    Albums tiles.
  - Not built: "Dual TF" in the subtitle, and the sort sheet's "Shuffle All Genres".
- **Boot logo: the owner dropped the stage line and the build stamp.** "Darwin III DAC ready / 100%" and
  "rs2player 0.2 · 480×800" are gone, along with the code that read the player's version (`bootart.version`).
  The full bar stays. The stack (card to bar) is centred on the screen.
- **The audit** treats a label that starts with a private-use glyph (U+E000.., the set) as an icon, as it already did
  for LVGL's symbols (U+F000..). The brightness icon is drawn in its own 20 px cell (`px_cell20`), so the panel's row
  keeps its height. In its text line it pushed the panel's last key off the screen in French and Russian at Big.
- **Tests:**
  - `test_icons_drawn_whole_and_centred`: the play key's icon at its size from the SVG geometry, centred, at Default
    and Big.
  - `test_genre_tiles`: name-to-icon and colour for 10 names; the date and the count; the accent and base pixels;
    the count at the right end.
  - The tests take the icons' codepoints from `icons.py` (`PX`).
  - `test_bootart.test_nothing_under_the_bar` replaces the stamp test.
- **Checks:** player and generator mutants 13 of 13 killed (`out/mut10.py`), boot logo mutants 6 of 6 killed
  (`out/mutlogo.py`).

## Round 11: covers over the text on Most played (player e94b5145, image 1757edc7)

- **The bug:** on Most played, Favorites and an album artist's or format's songs, an album cover was drawn over the
  song's title. These lists were set up without the cover column (`vl_set` thumbs 0), so the text started after a
  32 px icon. Their rows still named the album's folder, so the covers were still loaded and shown at thumb size.
  This has been so since covers came to the rows.
- **The fix:** these song lists get the cover column, as Songs has (`lib_cat_build`: `vl_set(..., flat_tab(), y)`).
- **The audit** now fails a picture that overlaps a sibling with text in it: "picture over text".
- **Test:** `test_library_audit` gives Comp and Two Disc a cover, audits Most played and Favorites at Default and Big,
  and checks that each row shows its cover. Mutants: the old line is caught by the audit ("picture over text" at
  x 75). With the audit rule also off, the old line passes, so the new rule is what catches it (`out/mut11.py`).

## Next rounds: the screens

The status of each mockup screen. "Not in the CFW" marks content the mockups show that the player has no data or
feature for. These are not built unless the owner asks for the feature itself.

| Screen | Layout change | Not in the CFW (mockup content) |
| --- | --- | --- |
| Status bar | Two pills: output on the left; volume and battery on the right | "DARWIN III" badge |
| Settings | Grouped cards (Audio & tuning, Playback & device), a summary line under each section, a NOS / Gain / Out strip | "HiBy OS · PureAudio R2R", "RS2 II" chip |
| Output | Done in round 4 | Gain "320 mW" |
| Music mode | Done in round 4 | The four filter names shown: the real ones come from the device's filter list |
| EQ & PEQ | Done in round 3 | — |
| MSEB | Tabs (Tone & bass / Vocals & air) | — (UI only; MSEB logic untouched) |
| Play / System | Done in round 4 | — |
| Library | Done in round 5 | "Recently played", "Scan TF" button (Rescan is in Settings), format / file-system line, TF1 / TF2 switch |
| Albums / Album | Done in rounds 5 and 6 | "Queue" button; sample rate, bit depth, year and length |
| Artists / Genres | Done in round 5; Genres tiles in round 10 | "Dual TF", "Shuffle All Genres" |
| Songs | Done in round 5 | Sample rate and bit depth per song |
| Files | Done in round 5 | TF1 / TF2 switch, item count |
| Playing | Done in round 6 | Queue; the status bar's pills |
| Up next | A queue view | The whole screen: the player plays a folder or album queue but has no view of it |
| Shortcut menu | Matches the CFW already; restyled by round 1 | — |
