# Personal interface languages

Open **Settings → General → Interface language**. English and Russian ship with Personal.
English is the default even if the browser is set to a different language. A change takes effect
in the current tab as soon as Personal saves it. Reload other tabs to pick it up. The selection
belongs to this Personal home and survives restarts. It does not change chat instructions,
conversation language, saved names, files or generated results.

## Add or update a language

Under **Add a language**, choose a trusted UTF-8 JSON file. Check the language code and
choose **Install and use**. For an existing code, **Replace and use** replaces the entire
catalog. Switch back to English or Русский with the same selector. Packs contain plain labels,
but can change what buttons say. Review the file before installing it.

Save this partial example as `es.json` to try it.

```json
{
  "version": 1,
  "locale": "es",
  "strings": {
    "Home": "Inicio",
    "Chat": "Chat",
    "Library": "Biblioteca",
    "Settings": "Ajustes",
    "General": "General",
    "Interface language": "Idioma de la interfaz",
    "Add a language": "Añadir un idioma",
    "Language saved": "Idioma guardado"
  }
}
```

## Writing a version 1 catalog

- Use a lowercase two- or three-letter language, optionally a title-case script and
  an uppercase or three-digit region, e.g. `es-MX`, `zh-Hant-TW`, `pt-BR`.
  The built-in English and Russian families are reserved.
- Keys match the **exact English source text**, including case, punctuation and whitespace.
  The shell, chat controls, Studio messages and usage labels use the same lookup.
  Preserve named placeholders such as `{count}` and their multiplicity. Untranslated
  labels fall back to English. Literal text outside these catalogs is not automatically translated.
- Use plain strings without markup, ASCII quotes, ampersands, control or formatting characters.
  Typographic quotation marks and apostrophes are supported. The file and normalized pack
  must fit 384 KiB, with up to 4,096 entries and 4,096 characters per string.
  A home supports 32 additional catalogs.
- The authenticated Personal API stores catalogs locally. A rejected file leaves the last
  working selection and translations intact. Packs do not install scripts, fonts or remote content.
