# Soundings

**Ask Maine's blue economy data, and your own files, in plain language, on your own computer.**

Soundings is a free app that answers questions about data and documents, with charts and sources. Its **Blue
Economy edition** comes with the Maine Blue Economy database ready to ask: fisheries and lobster, jobs and wages, the
ocean economy, housing, tourism, working waterfronts, and the Gulf of Maine's water from the estuaries to the deep
basins. Made at [Bigelow Laboratory for Ocean Sciences](https://www.bigelow.org).

![Soundings: starter questions for the Maine data, and the answer modes above the message box](docs/screenshots/start.png)

**A walkthrough with pictures:** [anas-abuamar.github.io/soundings](https://anas-abuamar.github.io/soundings/)

## Download

| | what you get | size |
|---|---|---|
| **[Soundings, Blue Economy edition](https://github.com/anas-abuamar/soundings/releases/latest/download/soundings-blue-economy.zip)** | the app and the Maine Blue Economy data, ready to ask | 17 MB |
| [The data alone](https://github.com/anas-abuamar/soundings/releases/latest/download/maine-blue-economy-data.zip) | the database (DuckDB), CSV and Parquet files, a page to browse it with nothing installed | 41 MB |
| [Soundings alone](https://github.com/anas-abuamar/soundings/releases/latest/download/soundings.zip) | the app, for your own files | 0.2 MB |

All releases: [Releases page](https://github.com/anas-abuamar/soundings/releases). Mac, Windows and Linux.

## Start with one command (Mac and Linux)

Open **Terminal** (on a Mac: Applications → Utilities → Terminal), paste this line and press Return:

```bash
curl -fsSL https://raw.githubusercontent.com/anas-abuamar/soundings/main/install.sh | bash
```

It downloads the Blue Economy edition into a `Soundings` folder in your home folder and starts it, with no macOS
security warnings. Then wait for the one-time setup (step 3 below). Next time, run the same line again, or
double-click `start.command` in `Soundings/local-rag`. On Linux, install [Ollama](https://ollama.com/download) first.

## Or start in three steps, by hand

1. **Unzip** the download anywhere you keep documents (not in a cloud-synced folder). You get a folder called
   `local-rag`.
2. **Double-click `start.command`** (Mac) or **`start.bat`** (Windows), or run `./start.sh` (Linux). The first time,
   the computer asks because the file came from the internet:
   - macOS 15 or later: click **Done**, open **System Settings → Privacy & Security**, and click **Open Anyway**.
   - Older macOS: right-click `start.command`, choose **Open**, then **Open** again.
   - Windows: **More info**, then **Run anyway**.
3. **Wait for the one-time setup.** The app opens in your browser and downloads what it needs, with a checklist and
   nothing to click: Ollama (which runs the AI models on your computer), a search model (620 MB) and a language
   model sized for your computer (4.6 GB on most laptops). A few minutes on a fast connection.

Then click a starter question, or ask your own. Next time, just double-click `start.command` (or `start.bat`).
Close its window to stop the app.

## Update it

When a new version is out, Soundings says so in a banner: click **Update now**. It downloads the new version (about
17 MB), puts it in place and restarts, keeping your collections, chats, notebooks, agents, settings, Python and models,
so nothing big downloads again. **Models → Updates** checks by hand and can **undo the last update**. (On Windows,
start Soundings again after the update. Versions before 0.7.0 have no updater: download 0.7.0 once, unzip it next
to the old folder and move your `collections` folder across.)

## Remove it

Close Soundings, then double-click **`uninstall.command`** (Mac) or **`uninstall.bat`** (Windows) in the `local-rag`
folder, or run `bash uninstall.sh` there (Linux). It asks before each step:
1. the AI models Soundings downloads (about 5 GB, kept by Ollama in `.ollama` in your home folder). Models you added
   yourself are kept. If you used these same models before Soundings, answer no;
2. the `local-rag` folder: the app, its Python, its own Ollama, and your chats, notebooks and collections.

Nothing else on the computer is changed by Soundings, so that is everything.

## What you can ask

**How two things relate, across fields.** "How do Gulf of Maine bottom temperatures relate to Maine lobster
landings?" Soundings finds both series, lines them up by year, works out how closely they move together (also
year to year, and with a delay), draws them, and lists the data's own cautions.

![A Connect answer: Gulf of Maine bottom temperature and Maine lobster landings](docs/screenshots/connect.png)

**Numbers and trends.** A how-much or by-year question becomes one database query, shown with its result as a
chart and the query itself, so you can check exactly which numbers were used.

![A numbers answer: the value of Maine lobster landings as a chart with its query](docs/screenshots/tables.png)

**What the documents say, with citations.** "Which datasets cover coastal employment, and what caveats come with
each?" Each statement cites the passage it comes from.

![A documents answer with numbered citations](docs/screenshots/documents.png)

**Your own files.** Make a collection in **Knowledge**, drop in PDFs, Word and Excel files, CSVs, databases or a
project's source code, and ask about them too, alone or together with the Maine data. Save answers to a notebook and
export it to Word.

**Your own named agents.** On the **Agents** page, set up an assistant for a job and give it a name: the model it
runs on, its instructions, the collections it knows, and whether it answers only from them or may also use what the
model knows. Start from a template (**Readable code writer**, **Maine data analyst**, **Paper reviewer**) or from
scratch, then choose it in the menu at the top like a model. Export an agent to a small file to share it; a colleague
imports it. The readable code writer follows your own project's code (link the folder in Knowledge) and writes plain,
commented code that people can review and change; give it a bigger model than the default for good code.

**Agent teams.** Put agents to work together on one question: a **panel** (each answers, a lead combines), a
**relay** (each takes the previous one's work a step further) or a **writer and reviewer** (draft, critique,
revision). Ready-made teams: **Code with a reviewer**, **Data question, explained** and **Data and papers panel**.
Each step shows in the answer; steps run one after another, so a team takes several times as long as one answer.

## What is in the Maine Blue Economy database

One file with 53,511 time series and 1.9 million values, from 1851 to today, each with its source, flags and
known traps:

- **Ocean accounts:** Maine DMR landings by species, county, town, port and zone; NOAA FOSS; lobster licences and
  trap tags; aquaculture leases; the ocean economy by sector (NOAA ENOW and NOEP); BLS, Census and BEA jobs, wages
  and income; sea and bottom temperature, sea level, weather, storms, beach monitoring, trawl surveys, climate
  indices.
- **The Maine data library:** 247 fact-checked series from the update of Steneck et al. (2011) "the gilded trap":
  dependence on lobster, prices and costs, exposure of towns and counties, housing, working waterfront, tourism,
  markets, finance, workforce, diversification, and the inputs of a blue-economy index.
- **Gulf of Maine water:** monthly temperature, salinity and chlorophyll from the NERACOOS buoys, 30 coastal and
  offshore stations, and Bigelow's Damariscotta River Time Series (DaRTS).

In the app this is two ready-made collections: **Maine Blue Economy** (the ocean accounts and the Gulf of Maine
water, where new chats start) and **Maine data library** (the library's series). Ask either one, or both at once by
adding the other with **+** above the message box.

[DATA.md](DATA.md) lists the sources, how to credit them, and what is left out.

## Good to know

- **Private by default.** The models run on your computer: your questions and files stay there. After the first
  setup it works without internet.
- **Ollama** runs the models. You do not install it: the app uses the one you have, or downloads the official one
  into its own folder. On Linux, install Ollama first: `curl -fsSL https://ollama.com/install.sh | sh`.
- **A slow or full computer?** On the **Models** page you can let an online service (OpenAI, Gemini, Claude,
  OpenRouter, with your own API key) write the answers instead of a local model. Search still runs on your computer.
- **Check the numbers.** Connect computes its figures itself, so they are exact for the series it picked (it names
  them, and **Use another series…** swaps one). A numbers answer shows its SQL query: the small default model often
  picks the wrong series or adds up the wrong rows, so read the query, or choose a bigger model (Models page) or an
  online service for SQL questions.
- Tested on an Intel Mac. Apple-silicon Macs, Windows and Linux are supported but have had less testing; please
  report problems in
  [Issues](https://github.com/anas-abuamar/soundings/issues).

## More

- **[The full guide](docs/GUIDE.md):** setting up in detail, collections, SQL answers, models and online services,
  privacy, the command line and Python, how it works, troubleshooting.
- **The data without the app:** the data download has `browse/index.html` (open it in any browser), CSV and Parquet
  files for Excel, R or Python, and tools for Claude Desktop and other MCP apps.
- **Licence:** the code is under the [MIT licence](LICENSE). The data keep their original holders' terms; see
  [DATA.md](DATA.md). The Bigelow Laboratory name and logos belong to Bigelow Laboratory.
