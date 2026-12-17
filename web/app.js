const form = document.querySelector("#compare-form");
const fileInput = document.querySelector("#spreadsheet");
const fileLabel = document.querySelector("#file-label");
const dropzone = document.querySelector("#dropzone");
const submitButton = document.querySelector("#submit-button");
const discoveryCheckbox = document.querySelector("#discover-unmatched");
const loading = document.querySelector("#loading");
const errorMessage = document.querySelector("#error-message");
const results = document.querySelector("#results");
const localServer = ["localhost", "127.0.0.1"].includes(location.hostname);
let reportUrl;

fileInput.addEventListener("change", () => {
  fileLabel.textContent = fileInput.files[0]?.name || "Drop a file here (optional)";
});

for (const eventName of ["dragenter", "dragover"]) {
  dropzone.addEventListener(eventName, (event) => {
    event.preventDefault();
    dropzone.classList.add("drag-over");
  });
}
for (const eventName of ["dragleave", "drop"]) {
  dropzone.addEventListener(eventName, (event) => {
    event.preventDefault();
    dropzone.classList.remove("drag-over");
  });
}
dropzone.addEventListener("drop", (event) => {
  const [file] = event.dataTransfer.files;
  if (!file) return;
  const transfer = new DataTransfer();
  transfer.items.add(file);
  fileInput.files = transfer.files;
  fileInput.dispatchEvent(new Event("change"));
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const file = fileInput.files[0];
  if (!file && !window.confirm("No game list was provided. Continue to search your Steam wishlist for store pages, legitimate free-game promotions, and price comparisons?")) {
    return;
  }
  const discover = discoveryCheckbox.checked || !file;
  errorMessage.hidden = true;
  results.hidden = true;
  loading.hidden = false;
  submitButton.disabled = true;
  submitButton.querySelector("span").textContent = "SCANNING...";
  if (reportUrl) URL.revokeObjectURL(reportUrl);

  try {
    const proxyUrl = window.STEAM_PROXY_URL?.trim();
    if (!proxyUrl && !localServer) {
      throw new Error("The Steam proxy is not configured. Set STEAM_PROXY_URL in web/config.js.");
    }
    if (proxyUrl) {
      if (file && file.size > 25 * 1024 * 1024) throw new Error("Choose a spreadsheet smaller than 25 MB.");
      const spreadsheet = file ? await readSpreadsheet(file) : { games: [], unknown: [] };
      const steam = await fetchSteamData(proxyUrl, form.elements.profile.value);
      const matches = compareWishlist(steam.games, spreadsheet.games);
      const matchedAppids = new Set(matches.map((match) => match.appid));
      const payload = {
        steam_id: steam.steam_id,
        uploaded_filename: file?.name || "No game list provided",
        wishlist_items: steam.wishlist_items,
        match_count: matches.length,
        no_match: Math.max(0, steam.wishlist_items - matches.length),
        unknown_platform: spreadsheet.unknown.length,
        unmatched_games: steam.games.filter((game) => !matchedAppids.has(game.appid)),
        discovery_enabled: discover,
        exact: matches.filter((match) => match.match_type === "Exact"),
        strong_fuzzy: matches.filter((match) => match.match_type === "Strong fuzzy"),
        review: matches.filter((match) => match.match_type === "Review"),
      };
      reportUrl = createReportUrl(matches, spreadsheet.unknown);
      payload.download_url = reportUrl;
      renderResults(payload);
    } else {
      const response = await fetch("/api/compare", {
        method: "POST",
        body: new FormData(form),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || "The comparison could not be completed.");
      payload.discovery_enabled = discover;
      renderResults(payload);
    }
  } catch (error) {
    errorMessage.textContent = error.message || "The comparison could not be completed.";
    errorMessage.hidden = false;
  } finally {
    loading.hidden = true;
    submitButton.disabled = false;
    submitButton.querySelector("span").textContent = "RUN COMPARISON";
  }
});

async function fetchSteamData(proxyUrl, profile) {
  let response;
  try {
    response = await fetch(proxyUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile }),
    });
  } catch {
    throw new Error("Could not reach the Steam proxy. Check its URL and deployment.");
  }
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.error || "Steam data could not be loaded.");
  if (!Array.isArray(payload.games) || !payload.steam_id) {
    throw new Error("The Steam proxy returned an invalid response.");
  }
  return payload;
}

async function readSpreadsheet(file) {
  if (!window.XLSX) throw new Error("The spreadsheet reader did not load. Check your internet connection and reload.");
  const suffix = file.name.split(".").pop().toLowerCase();
  if (!["csv", "xlsx", "xlsm"].includes(suffix)) {
    throw new Error("Upload a .csv, .xlsx, or .xlsm spreadsheet.");
  }
  const workbook = XLSX.read(await file.arrayBuffer(), { type: "array" });
  const sheet = workbook.Sheets[workbook.SheetNames[0]];
  const rows = XLSX.utils.sheet_to_json(sheet, { header: 1, defval: "", raw: false });
  if (!rows.length || !rows[0].length) throw new Error("The selected worksheet is empty.");
  const headers = rows[0].map((header) => String(header ?? "").trim());
  const column = (names, required = false) => {
    const index = headers.findIndex((header) => names.includes(normalizeTitle(header)));
    if (index < 0 && required) {
      throw new Error(`Could not find a ${names[0]} column. Found: ${headers.join(", ")}`);
    }
    return index;
  };
  const titleIndex = column(["game", "title", "name"], true);
  const platformIndex = column(["platform", "store", "service"]);
  const monthIndex = column(["hb choice month", "humble choice month", "bundle month", "month"]);
  const games = [];
  const unknown = [];
  for (const [index, row] of rows.slice(1).entries()) {
    const title = String(row[titleIndex] ?? "").trim();
    if (!title) continue;
    const platform = platformIndex < 0 ? "" : String(row[platformIndex] ?? "").trim();
    const month = monthIndex < 0 ? "" : String(row[monthIndex] ?? "").trim();
    const game = { title, platform, month, row_number: index + 2 };
    if (!platform) unknown.push(game);
    else games.push(game);
  }
  if (!rows.slice(1).some((row) => row.some((value) => String(value ?? "").trim()))) {
    throw new Error("No data rows were found in the spreadsheet.");
  }
  if (!games.length) throw new Error("No rows with a named platform were found. Check the Platform column.");
  return { games, unknown };
}

function normalizeTitle(value) {
  return String(value ?? "")
    .normalize("NFKD")
    .replace(/\p{M}/gu, "")
    .toLowerCase()
    .replace(/&/g, " and ")
    .replace(/[\u2010-\u2015]/g, "-")
    .replace(/[^a-z0-9]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function isExtra(title) {
  return [
    " dlc", " soundtrack", " artbook", " season pass", " expansion pass",
    " costume pack", " resource pack", " currency", " bonus content",
    " digital extras", " upgrade pack", " supporter pack",
  ].some((marker) => ` ${normalizeTitle(title)}`.includes(marker));
}

function compareWishlist(steamGames, sheetGames) {
  const candidates = new Map();
  for (const game of sheetGames) {
    if (isExtra(game.title)) continue;
    const key = normalizeTitle(game.title);
    if (key && !candidates.has(key)) candidates.set(key, game);
  }
  const matches = [];
  for (const steamGame of steamGames) {
    const query = normalizeTitle(steamGame.name);
    if (!query || !candidates.size) continue;
    const exact = candidates.get(query);
    if (exact) {
      matches.push(toMatch(steamGame, exact, 100, "Exact"));
      continue;
    }
    let best;
    for (const [key, game] of candidates) {
      const score = weightedRatio(query, key);
      if (!best || score > best.score) best = { game, score };
    }
    if (best && best.score >= 78) {
      matches.push(toMatch(
        steamGame,
        best.game,
        Math.round(best.score),
        best.score >= 90 ? "Strong fuzzy" : "Review",
      ));
    }
  }
  return matches;
}

function toMatch(steamGame, sheetGame, score, matchType) {
  return {
    steam_title: steamGame.name,
    appid: steamGame.appid,
    sheet_title: sheetGame.title,
    platform: sheetGame.platform,
    month: sheetGame.month,
    score,
    match_type: matchType,
  };
}

function weightedRatio(left, right) {
  const short = left.length <= right.length ? left : right;
  const long = left.length <= right.length ? right : left;
  const lengthRatio = long.length / Math.max(1, short.length);
  const scale = lengthRatio >= 1.5 ? 0.9 : 1;
  const base = indelRatio(left, right);
  const partial = partialRatio(short, long) * scale;
  const tokenSort = indelRatio(sortWords(left), sortWords(right)) * scale;
  const tokenPartial = partialRatio(sortWords(short), sortWords(long)) * scale;
  const tokenSet = tokenSetRatio(left, right) * scale;
  return Math.max(base, partial, tokenSort, tokenPartial, tokenSet);
}

function indelRatio(left, right) {
  let previous = Array.from({ length: right.length + 1 }, (_, index) => index);
  for (let i = 1; i <= left.length; i++) {
    const current = [i];
    for (let j = 1; j <= right.length; j++) {
      current[j] = left[i - 1] === right[j - 1]
        ? previous[j - 1]
        : Math.min(previous[j] + 1, current[j - 1] + 1);
    }
    previous = current;
  }
  const distance = previous[right.length];
  return left.length + right.length === 0
    ? 100
    : (left.length + right.length - distance) * 100 / (left.length + right.length);
}

function partialRatio(short, long) {
  if (!short) return 100;
  let best = 0;
  const windowSize = short.length;
  for (let start = 0; start <= long.length - windowSize; start++) {
    best = Math.max(best, indelRatio(short, long.slice(start, start + windowSize)));
    if (best === 100) return best;
  }
  return best;
}

function sortWords(value) {
  return value.split(" ").filter(Boolean).sort().join(" ");
}

function tokenSetRatio(left, right) {
  const leftWords = new Set(left.split(" ").filter(Boolean));
  const rightWords = new Set(right.split(" ").filter(Boolean));
  const common = [...leftWords].filter((word) => rightWords.has(word)).sort().join(" ");
  const leftOnly = [...leftWords].filter((word) => !rightWords.has(word)).sort().join(" ");
  const rightOnly = [...rightWords].filter((word) => !leftWords.has(word)).sort().join(" ");
  const leftCombined = [common, leftOnly].filter(Boolean).join(" ");
  const rightCombined = [common, rightOnly].filter(Boolean).join(" ");
  return Math.max(
    indelRatio(common, leftCombined),
    indelRatio(common, rightCombined),
    indelRatio(leftCombined, rightCombined),
  );
}

function createReportUrl(matches, unknown) {
  const workbook = XLSX.utils.book_new();
  const headers = [
    "Steam Game", "Steam App ID", "Spreadsheet Match", "Platform",
    "HB Choice Month", "Confidence", "Match Type", "Steam Store",
  ];
  const rows = [...matches]
    .sort((a, b) => b.score - a.score || a.steam_title.localeCompare(b.steam_title))
    .map((match) => [
      match.steam_title,
      match.appid,
      match.sheet_title,
      match.platform,
      match.month,
      `${match.score}%`,
      match.match_type,
      `https://store.steampowered.com/app/${match.appid}/`,
    ]);
  const report = XLSX.utils.aoa_to_sheet([headers, ...rows]);
  report["!cols"] = [34, 14, 38, 18, 22, 14, 18, 48].map((wch) => ({ wch }));
  report["!autofilter"] = { ref: report["!ref"] };
  XLSX.utils.book_append_sheet(workbook, report, "Wishlist Matches");
  if (unknown.length) {
    const unknownRows = [
      ["Spreadsheet Game", "Platform", "HB Choice Month", "Source Row"],
      ...unknown.map((game) => [game.title, game.platform, game.month, game.row_number]),
    ];
    const unknownSheet = XLSX.utils.aoa_to_sheet(unknownRows);
    unknownSheet["!cols"] = [42, 20, 24, 14].map((wch) => ({ wch }));
    unknownSheet["!autofilter"] = { ref: unknownSheet["!ref"] };
    XLSX.utils.book_append_sheet(workbook, unknownSheet, "Unknown Platform");
  }
  const data = XLSX.write(workbook, { bookType: "xlsx", type: "array" });
  return URL.createObjectURL(new Blob([data], {
    type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  }));
}

function renderResults(data) {
  const exactSection = document.querySelector("#exact-section");
  const fuzzySection = document.querySelector("#fuzzy-section");
  const emptyResults = document.querySelector("#empty-results");
  const exactList = document.querySelector("#exact-list");
  const fuzzyList = document.querySelector("#fuzzy-list");
  exactList.replaceChildren();
  fuzzyList.replaceChildren();

  document.querySelector("#result-meta").textContent =
    `${data.uploaded_filename}  /  SteamID64 ${data.steam_id}`;
  document.querySelector("#exact-count").textContent = data.exact.length;
  document.querySelector("#summary").replaceChildren(
    summaryCard(data.match_count, "TOTAL MATCHES"),
    summaryCard(data.exact.length, "EXACT MATCHES", true),
    summaryCard(data.strong_fuzzy.length, "STRONG FUZZY"),
    summaryCard(data.review.length, "NEEDS REVIEW"),
    summaryCard(data.no_match, "NO MATCH"),
  );
  document.querySelector("#download-link").href = data.download_url;

  exactSection.hidden = false;
  fuzzySection.hidden = data.strong_fuzzy.length + data.review.length === 0;
  emptyResults.hidden = data.match_count > 0;
  emptyResults.querySelector("p").textContent = data.uploaded_filename === "No game list provided"
    ? "No list was provided. Your wishlist games are ready to explore on stores, price-comparison sites, and legitimate free-game promotion pages."
    : "Your spreadsheet was scanned, but none of its listed games matched this wishlist. Check the profile and game/platform columns, then try again.";
  for (const match of data.exact) exactList.append(makeMatchRow(match, true));
  if (data.exact.length === 0) {
    const emptyExact = document.createElement("p");
    emptyExact.className = "match-empty";
    emptyExact.textContent = "No exact title matches in this scan.";
    exactList.append(emptyExact);
  }
  for (const match of [...data.strong_fuzzy, ...data.review]) fuzzyList.append(makeMatchRow(match));

  const unknownNote = document.querySelector("#unknown-note");
  unknownNote.hidden = data.unknown_platform === 0;
  unknownNote.textContent = data.unknown_platform
    ? `${data.unknown_platform} spreadsheet row${data.unknown_platform === 1 ? "" : "s"} had no platform set and were not used for matching. They are included on a separate tab in the report.`
    : "";
  renderDiscoveries(data.discovery_enabled ? data.unmatched_games || [] : []);
  results.hidden = false;
  results.scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderDiscoveries(games) {
  const section = document.querySelector("#discovery-section");
  const list = document.querySelector("#discovery-list");
  list.replaceChildren();
  section.hidden = games.length === 0;
  for (const game of games) {
    const card = document.createElement("article");
    card.className = "discovery-card";
    const title = document.createElement("h4");
    title.textContent = game.name || game.steam_title;
    const links = document.createElement("div");
    links.className = "discovery-links";
    const query = encodeURIComponent(game.name || game.steam_title);
    const destinations = [
      ["Steam", `https://store.steampowered.com/search/?term=${query}`],
      ["Epic Games", `https://store.epicgames.com/en-US/browse?q=${query}`],
      ["GOG", `https://www.gog.com/en/games?query=${query}`],
      ["Amazon", `https://www.amazon.com/s?k=${query}&i=videogames`],
      ["IsThereAnyDeal prices", `https://isthereanydeal.com/search/?q=${query}`],
      ["GG.deals prices", `https://gg.deals/games/?title=${query}`],
      ["Epic free games", "https://store.epicgames.com/en-US/free-games"],
    ];
    for (const [label, href] of destinations) {
      const link = document.createElement("a");
      link.href = href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = label;
      links.append(link);
    }
    card.append(title, links);
    list.append(card);
  }
}

function summaryCard(value, label, highlighted = false) {
  const card = document.createElement("div");
  card.className = `summary-card${highlighted ? " highlight" : ""}`;
  const amount = document.createElement("strong");
  amount.textContent = value;
  const caption = document.createElement("span");
  caption.textContent = label;
  card.append(amount, caption);
  return card;
}

function makeMatchRow(match, exact = false) {
  const row = document.createElement("article");
  row.className = "match-row";
  const name = document.createElement("div");
  name.className = "match-name";

  const title = document.createElement("a");
  title.className = "game-title match-link";
  title.href = `https://store.steampowered.com/app/${encodeURIComponent(match.appid)}/`;
  title.target = "_blank";
  title.rel = "noopener noreferrer";
  title.textContent = match.steam_title;

  const detail = document.createElement("div");
  detail.className = "matched-title";
  detail.textContent = `Sheet: ${match.sheet_title}${match.month ? ` · ${match.month}` : ""}`;
  const platform = document.createElement("span");
  platform.className = "platform-tag";
  platform.textContent = match.platform || "Steam";
  name.append(title, detail, platform);

  const score = document.createElement("div");
  score.className = "match-score";
  score.textContent = exact ? "100%" : `${match.score}%`;
  const type = document.createElement("small");
  type.textContent = match.match_type.toUpperCase();
  score.append(type);
  row.append(name, score);
  return row;
}
