"""VAT territory for the standard Austrian tax cases supported by this app."""

import re

EU_COUNTRIES = {
	"Austria",
	"Belgium",
	"Bulgaria",
	"Croatia",
	"Cyprus",
	"Czech Republic",
	"Denmark",
	"Estonia",
	"Finland",
	"France",
	"Germany",
	"Greece",
	"Hungary",
	"Ireland",
	"Italy",
	"Latvia",
	"Lithuania",
	"Luxembourg",
	"Malta",
	"Netherlands",
	"Poland",
	"Portugal",
	"Romania",
	"Slovakia",
	"Slovenia",
	"Spain",
	"Sweden",
}
EU_VAT_COUNTRIES = EU_COUNTRIES | {"Monaco", "Akrotiri and Dhekelia", "Czechia", "Österreich"}


def vat_territory(country: str | None, postcode: str | None = None, *, goods: bool) -> str | None:
	"""Return a VAT area, or None if the available address cannot decide it.

	The EU treats Northern Ireland as EU territory for goods only. Special
	territories never enable a country-wide automatic third-country rule.
	"""
	if not country:
		return None
	code = (postcode or "").strip().upper()
	if goods and country == "United Kingdom":
		code = re.sub(r"^(?:GB|UK)[- ]+", "", code)
		if not code:
			return None
		if code.startswith("BT"):
			return "EU"
	if goods and country == "Northern Ireland":
		return "EU"
	if country == "Spain" and re.fullmatch(r"(?:ES[- ]?)?(?:35|38|51|52)[0-9]{3}", code):
		# Canary Islands, Ceuta and Melilla are outside the EU VAT area.
		return "Third Country"
	return "EU" if country in EU_VAT_COUNTRIES else "Third Country"
