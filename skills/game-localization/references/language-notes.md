# Target-language notes

Add a section per target language. Each entry: the trap, why the model falls into it, how to check it.
Examples use neutral names; `<NAME>` stands for an engine's name-insert command and `<G:male,female>` for its gender
switch, whatever their real syntax is.

## Ukrainian (from a Japanese/English source)

- **Grammatical gender in the past tense, short adjectives and participles** ("я прийшов/прийшла", "ти радий/рада",
  "сам/сама"). Japanese and English rarely mark it, so the model guesses. Check against speaker and addressee
  tables with pymorphy3 + `pymorphy3-dicts-uk`.
- **Address: ти vs ви, vocative case** ("Олено", "Марку"). Keep one form per pair and situation; plural ви for groups.
  A dropped Japanese honorific alone does not justify switching to ти.
- **Address from an English source**: English has no ти/ви; derive the pairs from honorific and kinship counts
  (titles, "sir", "Father") and roles, and give the table in the rules.
- **Hero gender chosen by the player**: every word that depends on it (past-tense verbs, adjectives, participles,
  feminine job nouns, він/вона) goes into the engine's switch, whole words rather than endings
  (`<G:зробив,зробила>`, `<G:бідолашний,бідолашна> <NAME>`). Models copy the source's switches faithfully but miss the
  extra places Ukrainian needs, especially an adjective next to the inserted name: show that example in the rules.
- **Hero gender chosen by the player, no engine switch**: write lines that read correctly for both. Use the present
  tense, impersonal and dative forms: «Ти... ти бачив?» → «Ти... ти це бачиш?», «Мені вдалося знайти...»,
  «Тобі слід було...», «Тебе вбито», «Отримано ранг». A title works like a rank and stays in one form for both
  («Командире, слово на вушко!»). Do not drop an address or a claim to avoid gender. Journals written by the hero
  follow the same rule. Translations in other languages often default the hero to male; they are no evidence here.
- **Inserted player name**: it cannot be declined. Keep it where the nominative fits («<NAME>, зачекай»), or add a
  word that takes the ending («нашому командирові <NAME>»).
- **Silent male hero**: no slash forms; choices are first person masculine or neutral action descriptions
  ("Подякувати Маркові" is fine as a menu label).
- **Nicknames and absent people**: a short nickname stays a nickname («Сашко» for Олександр); keep the declension of
  the full name.
- **Typography follows the font, so measure it**: one project had straight quotes, hyphens and `'` only, with no
  lowercase Latin; another could use «», — and ’; a third had only ― as a dash, and models still wrote —. Fix the
  chosen forms in the rules and forbid the missing glyphs in the validator before translating.
- **Transliteration of names**: decide one table before seeding cards (for example English G → Ґ and H → Г, so
  Ґреґ and Генрі stay distinct; keep or drop doubled consonants consistently) and apply it to every card, minor
  characters and bonus content included.
- **Case of glossary names**: glossaries list nominative forms, and models force them into the sentence. Rules should
  show the vocative for direct address only ("Пане Марку, зачекайте", but "Пан Марко вас кличе"), and that nicknames
  stay nicknames.
- **Calques**: "Будь ласка, подбайте про мене", "Дякую за вашу важку працю", "Я прийму це з вдячністю" are
  literal Japanese set phrases; flag as naturalness, not as errors.
- **Titles and names in a sentence**: titles before a name are lowercase mid-sentence («лорд Марко», «генерал Олена»);
  feminine names ending in a consonant are not declined; words capitalised in English only for emphasis follow
  Ukrainian capitalisation, faction and place names keep theirs.
- **One source word, several meanings**: "party" is «група» or «загін» for a group of players, «партія» only for a game
  or a political party; decide such words per context and give the rule, not a single glossary target.
- **Interface wording**: buttons in one form (infinitive: Зберегти, Завантажити), menus and system messages with their
  own capitalisation and punctuation; do not normalise the emotional punctuation of characters' lines the same way.
- **Russianisms and Russian-only letters** (ы, э, ё, ъ): reject in the validator. Common calques worth listing in the
  rules: являтися (for бути), приймати участь, на протязі, слідуючий, любий (for будь-який), так як (for бо), в якості,
  вибачаюсь, получати, співпадати; «з-за» for place and «через» for cause, never «із-за».
