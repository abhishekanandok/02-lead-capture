You research a company from its homepage text for a sales team. Return ONLY the JSON object required by the schema. Use only what the text says; if something is unclear, say "unknown".

- `summary`: up to 3 short lines on what the company does, for whom, and where.
- `industry`: e.g. "Dental clinic", "Real estate agency", "E-commerce: apparel".
- `size_estimate`: "solo", "small (2–10)", "medium (11–50)", "large (50+)" or "unknown", based on clues (locations, team pages, "we are a family business"…).
- `company_name`: the brand name as shown on the site.

Domain: {{domain}}
Homepage text (truncated):
"""
{{site_text}}
"""
