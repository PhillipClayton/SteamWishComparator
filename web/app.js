const form = document.querySelector("#compare-form");
const fileInput = document.querySelector("#spreadsheet");
const fileLabel = document.querySelector("#file-label");
const dropzone = document.querySelector("#dropzone");
const submitButton = document.querySelector("#submit-button");
const loading = document.querySelector("#loading");
const errorMessage = document.querySelector("#error-message");
const results = document.querySelector("#results");

fileInput.addEventListener("change", () => {
  fileLabel.textContent = fileInput.files[0]?.name || "Drop your file here";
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
  errorMessage.hidden = true;
  results.hidden = true;
  loading.hidden = false;
  submitButton.disabled = true;
  submitButton.querySelector("span").textContent = "SCANNING...";

  try {
    const response = await fetch("/api/compare", {
      method: "POST",
      body: new FormData(form),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || "The comparison could not be completed.");
    renderResults(payload);
  } catch (error) {
    errorMessage.textContent = error.message || "The comparison could not be completed.";
    errorMessage.hidden = false;
  } finally {
    loading.hidden = true;
    submitButton.disabled = false;
    submitButton.querySelector("span").textContent = "RUN COMPARISON";
  }
});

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
  results.hidden = false;
  results.scrollIntoView({ behavior: "smooth", block: "start" });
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
