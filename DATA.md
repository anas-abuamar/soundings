# The Maine Blue Economy data: sources, credit and permissions

The Blue Economy edition of Soundings and the data download (`maine-blue-economy-data-<date>.zip`) hold the Maine
ocean accounts database that Bigelow Laboratory for Ocean Sciences assembled for the update of Steneck et al.
(2011) "the gilded trap", a Maine ocean account and the Gulf of Maine twin: 106 catalogued datasets, 55 of them with
numbers, 53,511 time series and 1,879,039 values.

Every series names its source, and every dataset has a card (`catalog/cards/<ID>.md`, also searchable in the app)
with its holder, coverage, access route and known traps.

## How to cite

Please cite the original source of the numbers you use (it is on each series and card), and this database:

> Bigelow Laboratory for Ocean Sciences (2026). Maine Blue Economy data: the Maine ocean accounts database,
> December 2026 release. https://github.com/anas-abuamar/soundings

## Republished with permission

- **NOEP**, the National Ocean Economics Program (dataset E16: the ocean economy of Maine, its coastal counties and
  US coastal states, 2005-2021).
- **Maine Department of Marine Resources** (landings, licences and trap tags, aquaculture leases, Boothbay Harbor
  temperature, the inshore trawl survey). DMR asks to be credited on every use.
- **DaRTS**, the Damariscotta River Time Series of Bigelow Laboratory (D. Fields lab, Bigelow Semester; dataset
  W02).

## Other sources

US government works (public domain) and open data, each credited on its card: NOAA (FOSS, ENOW, CO-OPS, NDBC,
NCEI GHCN-Daily and Storm Events, CPC, OISST, CSVI, EDAB ecodata, Stock SMART, PMEL), NERACOOS and the University of
Maine, NASA SeaBASS (GNATS), BLS, the US Census Bureau, BEA, Fisheries and Oceans Canada (Open Government Licence -
Canada), Smart Atlantic (CC BY 4.0), Maine Revenue Services, MaineHousing, Maine DEP Healthy Beaches, HURDAT2, and
the sources named in the library catalog (`library/catalog.csv` in the data download).

## Left out

- **PSP shellfish toxicity** (X03) and the HAB index built from it (T05): internal monitoring data, never published.
- **Personal or confidential data**: none. Harvester-level landings, trawl tow records and leaseholder names were
  never loaded; waitlists and permit files were reduced to counts.
- **Coming later**: the Continuous Plankton Recorder series (V10) and the Gulf of Maine papers of the literature
  search, both cleared for publication but held on Bigelow's computing cluster.

The data download's `EXCLUDED.md` gives the details.

## Before you use the numbers

- An empty value is never zero: each value has a flag, and `flag_legend` says what it means (suppressed,
  confidential, preliminary, ...).
- Check a series' landmines (`series.landmine_ids`) before comparing years: reporting changes, new industry
  definitions, nominal dollars. 2025 Maine DMR values are preliminary.
