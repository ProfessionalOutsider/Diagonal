# Community plugins

Diagonal does **not** include vehicle-specific plugins in this repository. Plugins are external, community-provided add-ons and are not maintained by the Diagonal project.

If you use a community plugin:

- Review its source and safety classification carefully.
- Check it offline with the built-in linter:

  ```bash
  python3 tools/diagonal_lint.py --replay <plugin>.json
  ```

- Use only invented test VINs in `fixtures`. Never publish real VINs or vehicle data.

The linter can help identify read-only and interactive actions, but it does not guarantee safety. Please review community plugins carefully before use.

## Experimental plugins

Experimental plugins are hidden by default. Enable **Settings → Language, Theme & Developer → Developer options → Show experimental actuator plugins** to show them. Safety checks still apply.
