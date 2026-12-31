"use strict";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/** Calls Jobcu's engine. Changes carry the X-Jobcu header, which the engine requires. */
async function api(path, { method = "GET", body } = {}) {
  const options = { method, headers: {} };
  if (method !== "GET") options.headers["X-Jobcu"] = "1";
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    document.getElementById("engine-problem").hidden = false;
    throw new Error("Jobcu's engine isn't answering.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    // Jobcu's own messages are plain sentences; anything else gets a general one.
    const message = typeof data.detail === "string" ? data.detail : "";
    throw new Error(message || "Something went wrong. Please try again.");
  }
  return data;
}

/** Creates an element. Text is always set as text, never as HTML. */
function el(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (value === false || value === null || value === undefined) continue;
    if (name === "text") node.textContent = value;
    else if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else node.setAttribute(name, value === true ? "" : value);
  }
  for (const child of children) if (child) node.append(child);
  return node;
}

function setStatus(element, kind, text) {
  element.hidden = !text;
  element.className = `status ${kind}`;
  element.textContent = text || "";
}

/** Disables a button while `work` runs, so it can't be pressed twice. */
async function busy(button, work) {
  button.disabled = true;
  try {
    return await work();
  } finally {
    button.disabled = false;
  }
}

const $ = (id) => document.getElementById(id);

// ---------------------------------------------------------------------------
// Views
// ---------------------------------------------------------------------------

const VIEWS = ["search", "review", "settings"];
const state = {
  settings: null, documents: null, provider: null, search: null, usage: null, quality: null,
  latestSearchId: null,  // the newest search; an older one picked from the list is read-only
  renderedJobsKey: null,
};

function showView() {
  const hash = location.hash.replace("#/", "");
  const requested = hash === "score-check" ? "review" : hash;
  const view = VIEWS.includes(requested) ? requested : "search";
  for (const name of VIEWS) $(`view-${name}`).hidden = name !== view;
  for (const link of document.querySelectorAll("[data-view-link]")) {
    if (link.dataset.viewLink === view
        || (view === "review" && link.dataset.viewLink === "settings")) {
      link.setAttribute("aria-current", "page");
    }
    else link.removeAttribute("aria-current");
  }
  if (view === "search") renderChecklist();
  if (view === "review") loadQuality();
}

// ---------------------------------------------------------------------------
// Search view: setup checklist
// ---------------------------------------------------------------------------

const PLAN_SETUP = {
  chatgpt: "Sign in with ChatGPT and pick a model.",
  claude: "Set up Claude Code with your Claude plan and pick a model.",
  gemini_plan: "Set up Antigravity CLI with your Google account and pick a model.",
};

/** Whether a plan provider can answer: ChatGPT signed in, or Claude Code / Antigravity ready. */
function planReady(providerId) {
  if (providerId === "claude") return Boolean(state.settings.claude?.ready);
  if (providerId === "gemini_plan") return Boolean(state.settings.gemini_plan?.ready);
  return Boolean(state.settings.chatgpt?.plan_allowed);
}

function renderChecklist() {
  const list = $("setup-checklist");
  const settings = state.settings;
  if (!settings || !state.documents) return;
  const provider = settings.providers.find((p) => p.id === settings.ai.provider);
  const connected = provider?.plan ? planReady(provider.id)
    : Boolean(provider && (provider.key.saved || provider.key_optional));
  const aiReady = Boolean(provider && connected
    && settings.ai.model.trim() && (!provider.needs_base_url || settings.ai.base_url.trim()));
  const items = [
    ["Your AI", aiReady,
      aiReady ? `${provider.name} · ${settings.ai.model}` : provider?.plan
        ? PLAN_SETUP[provider.id] : "Choose a provider, save your key and pick a model.",
      el("a", { class: "button", href: "#/settings", text: "Set up AI" })],
    ...["cv", "cover_letter"].map((kind) => {
      const info = state.documents[kind];
      return [DOCUMENT_LABELS[kind], Boolean(info), info ? info.original_name
        : kind === "cv" ? "Your experience, skills and qualifications." : "What you enjoy and the work you want.",
      el("button", { type: "button", class: "secondary", text: `Add ${DOCUMENT_LABELS[kind]}`,
        onclick: () => document.querySelector(`[data-document="${kind}"] input[type="file"]`).click() })];
    }),
  ];
  const ready = items.every(([, done]) => done);
  $("setup-card").hidden = ready;
  $("setup-count").textContent = `${items.filter(([, done]) => done).length} of 3 ready`;
  list.replaceChildren(
    ...items.map(([label, done, detail, action], index) =>
      el(
        "li",
        { class: done ? "done" : "" },
        el("span", { class: "mark", "aria-hidden": "true", text: done ? "✓" : String(index + 1) }),
        el("div", { class: "setup-step" },
          el("strong", { text: `${label}${done ? " · ready" : ""}` }),
          el("p", { class: "muted", text: detail }), done ? null : action),
      ),
    ),
  );
  const sameForm = !state.budgetForm || state.budgetForm === JSON.stringify(readSearchForm());
  const budgetProblem = sameForm ? state.usage?.search_budget_problem : null;
  $("start-search").disabled = !ready || Boolean(budgetProblem) || state.search?.status === "running";
  $("search-readiness").textContent = budgetProblem || (ready
    ? "Your setup is ready. Test your AI connection in Settings before your first search."
    : "Before searching: " + items.filter(([, done]) => !done).map(([label]) => label).join(", ") + ".");
}

// ---------------------------------------------------------------------------
// Search view: documents and "What Jobcu understood"
// ---------------------------------------------------------------------------

const DOCUMENT_LABELS = { cv: "CV", cover_letter: "Cover letter" };

async function loadDocuments() {
  const data = await api("/api/documents");
  state.documents = data.documents;
  for (const row of document.querySelectorAll("[data-document]")) {
    const kind = row.dataset.document;
    renderDocumentRow(row, kind, data.documents[kind], data.accepted[kind]);
  }
  renderChecklist();
}

function renderDocumentRow(row, kind, info, accepted) {
  const types = accepted.map((ext) => ext.slice(1).toUpperCase()).join(", ");
  const picker = el("input", { type: "file", accept: accepted.join(","), hidden: true });
  const message = el("span", { class: "doc-message", role: "alert" });
  const chooseButton = el("button", {
    type: "button",
    class: info ? "secondary" : "",
    text: info ? "Replace" : "Choose file…",
    onclick: () => picker.click(),
  });

  picker.addEventListener("change", async () => {
    const file = picker.files[0];
    if (!file) return;
    message.textContent = "";
    await busy(chooseButton, async () => {
      chooseButton.textContent = "Reading…";
      try {
        const saved = await uploadDocument(kind, file);
        state.documents[kind] = saved;
        renderDocumentRow(row, kind, saved, accepted);
        renderChecklist();
      } catch (error) {
        chooseButton.textContent = info ? "Replace" : "Choose file…";
        message.textContent = error.message;
      }
    });
  });

  const actions = el("div", { class: "doc-actions" }, chooseButton);
  if (info) {
    actions.append(
      el("button", {
        type: "button",
        class: "link",
        text: "Remove",
        onclick: async (event) => {
          if (!confirm(`Remove your ${DOCUMENT_LABELS[kind].toLowerCase()} from Jobcu?`)) return;
          await busy(event.target, async () => {
            await api(`/api/documents/${kind}`, { method: "DELETE" });
            state.documents[kind] = null;
            renderDocumentRow(row, kind, null, accepted);
            renderChecklist();
          });
        },
      }),
    );
  }

  const name = info
    ? el(
        "span",
        { class: "doc-name" },
        el("span", { text: info.original_name }),
        el("small", { class: "muted", text: ` · added ${formatDate(info.uploaded_at)}` }),
      )
    : el("span", { class: "doc-name muted", text: `Not added yet (${types})` });

  row.replaceChildren(
    el("span", { class: "doc-label", text: DOCUMENT_LABELS[kind] }),
    name,
    actions,
    picker,
    message,
  );
}

async function uploadDocument(kind, file) {
  const form = new FormData();
  form.append("file", file);
  let response;
  try {
    response = await fetch(`/api/documents/${kind}`, {
      method: "POST",
      headers: { "X-Jobcu": "1" },
      body: form,
    });
  } catch {
    $("engine-problem").hidden = false;
    throw new Error("Jobcu's engine isn't answering.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || "Jobcu couldn't add this file.");
  return data;
}

function formatDate(isoText) {
  return new Date(isoText).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

const SENIORITY = {
  student: "Student",
  graduate_or_entry: "Graduate / entry level",
  junior: "Junior",
  mid: "Mid-level",
  senior: "Senior",
  lead_or_principal: "Lead / principal",
  unclear: "Unclear",
};
const WORK_MODE = {
  remote: "Remote",
  hybrid: "Hybrid",
  on_site: "On-site",
  flexible: "Flexible",
  not_stated: "Not stated",
};

function renderProfile(profile) {
  const section = (title, ...content) =>
    el("section", { class: "profile-section" }, el("h3", { text: title }), ...content);
  const text = (value, fallback = "Not stated") =>
    el("p", { class: value ? "" : "muted", text: value || fallback });
  const chips = (items) =>
    items.length
      ? el("ul", { class: "chips" }, ...items.map((item) => el("li", { text: item })))
      : text("");
  const bullets = (items, fallback = "None stated") =>
    items.length ? el("ul", {}, ...items.map((item) => el("li", { text: item }))) : text("", fallback);

  const yearsText = (value, what) => (value === null ? `${what}: not clear` : `${what}: about ${value} years`);
  const years = [
    yearsText(profile.years_full_time_experience, "Full-time work"),
    yearsText(profile.years_student_or_part_time_experience, "Internships, student and part-time work"),
  ];
  const languages = profile.languages.map((lang) => {
    let level = lang.level_as_written || "level not stated";
    if (lang.cefr) {
      const cefr = lang.cefr === "native" ? "native" : lang.cefr;
      level += lang.cefr_is_estimate ? ` (about ${cefr}, estimated)` : ` (${cefr})`;
    }
    return `${lang.language}: ${level}`;
  });
  const education = profile.education.map((item) =>
    [item.degree, item.institution, item.finished].filter(Boolean).join(" · "),
  );

  return [
    section("Summary", text(profile.summary)),
    section("Current or most recent role in your history", text(profile.current_or_last_role)),
    section("Field", text(profile.field)),
    section(
      "Experience",
      text(`Level: ${SENIORITY[profile.seniority]}`),
      bullets(years),
      el("p", { class: "muted", text: profile.experience_note }),
    ),
    section("Skills", chips(profile.skills)),
    section("Technical areas", chips(profile.technical_areas)),
    section("Education", bullets(education, "Not stated")),
    section("Languages", bullets(languages, "Not stated")),
    section("Roles you're looking for", chips(profile.target_roles)),
    section("Fields you're looking for", chips(profile.target_fields)),
    section("Preferences", bullets(profile.preferences)),
    section(
      "Remote, hybrid or on-site wishes in your documents",
      text(WORK_MODE[profile.work_mode_preference]),
    ),
    section("Dealbreakers", bullets(profile.dealbreakers)),
    section(
      "Work permit or visa",
      text(profile.work_authorisation, "Not stated in your documents, so Jobcu doesn't assume anything."),
    ),
    section(
      "Left out because it was about one specific application",
      bullets(profile.ignored_as_application_specific, "Nothing"),
    ),
  ];
}

const POSTED_WITHIN = { 6: "6 hours", 24: "24 hours", 48: "48 hours", 72: "72 hours", 168: "1 week" };

/** The choices made on the search screen, which are filters rather than part of the profile. */
function renderSearchChoices(form) {
  const section = (title, ...content) =>
    el("section", { class: "profile-section" }, el("h3", { text: title }), ...content);
  const postedWithin = POSTED_WITHIN[form.posted_within_hours]
    || (form.posted_within_hours ? `${form.posted_within_hours} hours` : "");
  return [
    section("Posted within", el("p", { text: postedWithin })),
    section(
      "Job types",
      el("p", { text: form.job_types.map((type) => JOB_TYPE_LABELS[type]).join(", ") }),
    ),
    section(
      "Remote jobs",
      el("p", {
        text: form.exclude_remote
          ? "Left out: fully remote jobs aren't shown (hybrid and on-site jobs are)."
          : "Included",
      }),
    ),
  ];
}

function renderLocation(location) {
  const section = (title, ...content) =>
    el("section", { class: "profile-section" }, el("h3", { text: title }), ...content);
  const items = [section("Where you want to work", el("p", { text: location.understood_as }))];
  if (location.places.length) {
    items.push(
      section(
        "Places",
        el(
          "ul",
          {},
          ...location.places.map((place) =>
            el("li", {
              text:
                `${place.name}${place.local_name !== place.name ? ` (${place.local_name})` : ""}` +
                (place.radius_km ? `, within ${place.radius_km} km` : ""),
            }),
          ),
        ),
      ),
    );
  }
  const checked = (location.conditions || []).filter((c) => c.status !== "not_checked");
  if (checked.length) {
    items.push(
      section(
        "Conditions Jobcu checked",
        el("ul", { class: "conditions" }, ...checked.map(conditionLine)),
      ),
    );
  }
  const aboutJob = (location.conditions || []).filter(
    (c) => !c.switched_off && c.kind === "about_job",
  );
  if (aboutJob.length) {
    items.push(
      section(
        "Job preferences",
        el("p", { class: "muted", text: "Used when scoring, not as a location filter:" }),
        el(
          "ul",
          { class: "conditions" },
          ...aboutJob.map((c) => el("li", {}, el("strong", { text: `"${c.text}"` }))),
        ),
      ),
    );
  }
  const open = (location.conditions || []).filter(
    (c) => c.status === "not_checked" && c.kind !== "about_job",
  );
  if (open.length || location.not_checked_yet.length) {
    const lines = open.length
      ? open.map((c) => el("li", {}, el("strong", { text: `"${c.text}"` }),
                           el("span", { text: ` — ${c.note || "not checked"}` })))
      : [el("li", { text: location.not_checked_yet.join("; ") })];
    items.push(
      section(
        "Not checked",
        el("p", { class: "muted", text: "Jobcu shows these but doesn't filter on them:" }),
        el("ul", { class: "conditions" }, ...lines),
      ),
    );
  }
  return items;
}

function conditionLine(condition) {
  const how = {
    town_size: "worked out from Jobcu's own town and population figures",
    towns_that_fit: "only the places found",
    towns_to_avoid: "the places found are left out",
  }[condition.kind] || "checked";
  const how_checked = condition.switched_off ? "switched off by you" : howChecked(condition);
  const parts = [
    el("strong", { text: `"${condition.text}"` }),
    el("span", { text: ` — ${condition.understood_as} ` }),
    el("span", {
      class: condition.switched_off || condition.status === "estimate"
        ? "check-estimate" : "check-verified",
      text: how_checked,
    }),
  ];
  if (condition.note) parts.push(el("p", { class: "muted", text: condition.note }));
  if (condition.towns?.length || condition.regions?.length) {
    parts.push(el("p", { class: "muted", text:
      `${how}: ${placesText(condition.towns, condition.regions, condition.exceptions)}` }));
  } else if (condition.kind === "near") {
    parts.push(el("p", { class: "muted", text: nearSummary(condition) }));
  } else if (condition.kind === "countries_that_fit" || condition.kind === "countries_to_avoid") {
    const which = condition.kind === "countries_that_fit" ? "Countries that fit" : "Countries left out";
    parts.push(el("p", { class: "muted",
                         text: `${which}: ${countryList(condition.countries || []) || "none"}.` }));
  } else if (condition.kind === "town_size") {
    const size = condition.min_share_of_country
      ? `at least ${(condition.min_share_of_country * 100).toFixed(2)}% of the country's people`
      : `at least ${(condition.min_people || 0).toLocaleString()} people`;
    parts.push(el("p", { class: "muted", text: `Towns with ${size} (${how}).` }));
  }
  if (condition.sources?.length) {
    parts.push(
      el(
        "p",
        { class: "muted" },
        el("span", { text: "Sources: " }),
        ...condition.sources.slice(0, 5).flatMap((source, index) => [
          index ? el("span", { text: ", " }) : el("span", {}),
          el("a", { href: safeUrl(source.url), target: "_blank", rel: "noopener noreferrer",
                    text: source.title || new URL(source.url).hostname }),
        ]),
      ),
    );
  }
  return el("li", {}, ...parts);
}

const TRAVEL_MODES = {
  transit: "by public transport",
  drive: "by car",
  walk: "on foot",
  bicycle: "by bike",
};

const COUNTRY_NAMES = new Intl.DisplayNames(["en"], { type: "region" });
const countryList = (codes) => codes.map((code) => COUNTRY_NAMES.of(code) || code).join(", ");

/** A list of names, cut short: "Dresden, Leipzig and 40 more". */
function listOf(names, most = 12) {
  return names.slice(0, most).join(", ") + (names.length > most ? ` and ${names.length - most} more` : "");
}

/** Whole regions and towns: "all of Saxony, Thuringia (except Leipzig); Gelsenkirchen". */
function placesText(towns, regions, exceptions) {
  const parts = [];
  if ((regions || []).length) {
    const except = (exceptions || []).length
      ? ` (except ${listOf(exceptions.map((town) => town.name))})` : "";
    parts.push(`all of ${regions.map((region) => region.name).join(", ")}${except}`);
  }
  if ((towns || []).length) parts.push(listOf(towns.map((town) => town.name)));
  return parts.join("; ");
}

/** The same places as entries of an Edit list: towns, "All of Saxony", "Except Leipzig". */
function placeEntries(towns, regions, exceptions) {
  return [
    ...(towns || []).map((town) => town.name),
    ...(regions || []).map((region) => `All of ${region.name}`),
    ...((regions || []).length ? exceptions || [] : []).map((town) => `Except ${town.name}`),
  ].join(", ");
}

const PLACE_LIST_HINT = "Separate places with commas. \u201CAll of …\u201D is a whole state, " +
  "county or district; \u201CExcept …\u201D is a town inside it that is the other way.";

/** "towns with at least 250,500 people" or "Munich, Augsburg" for a "near" condition. */
function anchorText(anchor) {
  if (!anchor) return "the places you named";
  const parts = [];
  const towns = [...(anchor.named || []), ...(anchor.researched || [])];
  if (towns.length || (anchor.researched_regions || []).length) {
    parts.push(placesText(towns, anchor.researched_regions, anchor.exceptions));
  }
  if (anchor.min_share_of_country) {
    parts.push(`towns with at least ${+(anchor.min_share_of_country * 100).toPrecision(6)}% of the country's people`);
  } else if (anchor.min_people) {
    parts.push(`towns with at least ${anchor.min_people.toLocaleString()} people`);
  }
  if ((anchor.countries_fit || []).length) parts.push(`in ${countryList(anchor.countries_fit)}`);
  if ((anchor.countries_avoided || []).length) {
    parts.push(`not in ${countryList(anchor.countries_avoided)}`);
  }
  const avoided = placesText(anchor.avoided, anchor.avoided_regions, anchor.exceptions);
  const except = avoided ? `, but never ${avoided}` : "";
  return (parts.join("; ") || anchor.description || "the places you named") + except;
}

function nearSummary(condition) {
  const limit = condition.max_minutes
    ? `${condition.max_minutes} minutes ${TRAVEL_MODES[condition.travel_mode] || ""}`
    : `${condition.max_km} km`;
  return `Within ${limit.trim()} of ${anchorText(condition.anchor)}.`;
}

function howChecked(condition) {
  if (condition.kind === "near" && condition.max_minutes) {
    if (condition.anchor?.research_status === "not_checked") return "reference cities are not checked";
    if (condition.anchor?.research_status === "estimate") return "reference cities are AI estimates";
    if (!condition.anchor?.research_status &&
        (condition.anchor?.looked_up || condition.anchor?.look_up || condition.note)) {
      return "reference city facts need checking";
    }
    if ((condition.anchor?.reference_checks || []).some((city) => city.meets === null)) {
      return "some reference cities are not checked";
    }
    const journeys = Object.values(condition.travel || {});
    const ways = journeys.flatMap((j) => [j.by, ...Object.values(j.by_town || {})]);
    if (!ways.length) return "journeys are not checked";
    if (ways.includes("AI estimate")) return "travel times include AI estimates";
    if (journeys.some((j) => (j.unchecked || []).length)) return "some journeys are not checked";
    return ways.includes("Google Maps") ? "travel times from Google Maps" : "worked out by Jobcu";
  }
  if (condition.changed_by_you) return "changed by you";
  if (condition.status === "estimate") return "AI estimate — please check";
  return condition.kind === "town_size" ? "worked out by Jobcu" : "checked on the web";
}

// ---------------------------------------------------------------------------
// Correcting the conditions after a search
// ---------------------------------------------------------------------------

const TOWN_LIST_LABELS = {
  towns_that_fit: "Only these places",
  towns_to_avoid: "These places are left out",
};
let newConditions = 0;

function openConditionEditor() {
  const location = state.search?.result.location;
  if (!location) return;
  const conditions = (location.conditions || []).map((condition, index) => ({ condition, index }));
  const aboutPlaces = conditions.filter(({ condition }) => condition.kind !== "about_job");
  const aboutJob = conditions.filter(({ condition }) => condition.kind === "about_job");
  $("conditions-editor").replaceChildren(
    ...aboutPlaces.map(({ condition, index }) => conditionEditor(condition, index)),
  );
  $("conditions-empty").hidden = aboutPlaces.length > 0;
  $("conditions-about-job").hidden = !aboutJob.length;
  $("conditions-about-job").textContent = aboutJob.length
    ? `About the job rather than the place, so the scores take these into account: ${aboutJob
        .map(({ condition }) => `"${condition.text}"`).join(", ")}.`
    : "";
  setStatus($("conditions-status"), "", "");
  $("conditions-dialog").showModal();
}

function conditionEditor(condition, index) {
  const id = `condition-${index}`;
  const block = el("fieldset", { class: "condition-edit", "data-original": String(index) });
  const reading = condition.status === "not_checked"
    ? `Not checked: ${condition.note || "Jobcu couldn't check this."}`
    : `Jobcu read it as: ${condition.understood_as} (${howChecked(condition)})`;
  block.append(
    el("label", { class: "check" },
       el("input", { type: "checkbox", name: "use", checked: !condition.switched_off }),
       el("span", { text: "Use this condition" })),
    el("div", { class: "field" },
       el("label", { for: `${id}-text`, text: "Your words" }),
       el("input", { type: "text", id: `${id}-text`, name: "text", value: condition.text,
                     maxlength: "500", spellcheck: "false" }),
       el("small", { class: "muted",
                     text: "Change the wording and Jobcu checks it again with your AI." })),
    el("p", { class: "muted", text: reading }),
  );
  if (TOWN_LIST_LABELS[condition.kind]) {
    block.append(el("div", { class: "field" },
      el("label", { for: `${id}-towns`, text: TOWN_LIST_LABELS[condition.kind] }),
      el("textarea", { id: `${id}-towns`, name: "towns", rows: "3", spellcheck: "false",
                       text: placeEntries(condition.towns, condition.regions,
                                          condition.exceptions) }),
      el("small", { class: "muted", text: `${PLACE_LIST_HINT} Remove a place or add one.` }),
    ));
  }
  if (condition.kind === "town_size") {
    const share = condition.min_share_of_country;
    // Shown in the unit the condition was written in: people, or a share of the country.
    const value = share ? +(share * 100).toPrecision(6) : condition.min_people || 0;
    block.append(el("div", { class: "field" },
      el("label", { for: `${id}-size`, text: "Smallest town" }),
      el("div", { class: "size" },
        el("input", { type: "number", id: `${id}-size`, name: share ? "share" : "people",
                      min: "0", step: "any", value: String(value), "data-was": String(value) }),
        el("span", { text: share ? "% of the country's people" : "people" })),
    ));
  }
  if (condition.kind === "near") block.append(...nearEditor(condition, id));
  if (condition.anchor?.reference_checks?.length) {
    block.append(el("details", {},
      el("summary", { text: "Reference city checks" }),
      el("ul", {}, ...condition.anchor.reference_checks.map((city) => el("li", {
        text: `${city.name}: ${city.meets === true ? "meets the condition" :
          city.meets === false ? "does not meet the condition" : "not checked"}` +
          (city.evidence ? ` — ${city.evidence}` : ""),
      }))),
    ));
  }
  if (condition.status === "not_checked" ||
      (condition.anchor?.reference_checks || []).some((city) => city.meets === null)) {
    block.append(el("label", { class: "check" },
      el("input", { type: "checkbox", name: "check_again" }),
      el("span", { text: "Try to check it again" })));
  }
  return block;
}

/** The limit and the reference places of a "near" condition, as fields. */
function nearEditor(condition, id) {
  const fields = [];
  if (condition.max_minutes) {
    const mode = condition.travel_mode || "transit";
    fields.push(el("div", { class: "field" },
      el("label", { for: `${id}-minutes`, text: "Time limit" }),
      el("div", { class: "size" },
        el("input", { type: "number", id: `${id}-minutes`, name: "max_minutes", min: "1",
                      max: "600", step: "1", value: String(condition.max_minutes),
                      "data-was": String(condition.max_minutes) }),
        el("span", { text: "minutes" }),
        el("select", { name: "travel_mode", "data-was": mode, "aria-label": "How you travel" },
          ...Object.entries(TRAVEL_MODES).map(([value, text]) =>
            el("option", { value, text, selected: value === mode }))),
      ),
    ));
  } else if (condition.max_km) {
    fields.push(el("div", { class: "field" },
      el("label", { for: `${id}-km`, text: "Distance limit" }),
      el("div", { class: "size" },
        el("input", { type: "number", id: `${id}-km`, name: "max_km", min: "1", step: "any",
                      value: String(condition.max_km), "data-was": String(condition.max_km) }),
        el("span", { text: "km in a straight line" }),
      ),
    ));
  }
  const anchor = condition.anchor || {};
  const share = anchor.min_share_of_country;
  if (share || anchor.min_people) {
    const value = share ? +(share * 100).toPrecision(6) : anchor.min_people;
    fields.push(el("div", { class: "field" },
      el("label", { for: `${id}-size`, text: "Measured to towns with at least" }),
      el("div", { class: "size" },
        el("input", { type: "number", id: `${id}-size`, name: share ? "share" : "people",
                      min: "0", step: "any", value: String(value), "data-was": String(value) }),
        el("span", { text: share ? "% of the country's people" : "people" }),
      ),
    ));
  }
  const towns = [...(anchor.named || []), ...(anchor.researched || [])];
  const regions = anchor.researched_regions || [];
  if (towns.length || regions.length) {
    fields.push(el("div", { class: "field" },
      el("label", { for: `${id}-towns`, text: "Measured to these places" }),
      el("textarea", { id: `${id}-towns`, name: "towns", rows: "3", spellcheck: "false",
                       text: placeEntries(towns, regions, anchor.exceptions) }),
      el("small", { class: "muted", text: PLACE_LIST_HINT }),
    ));
  }
  const avoidedRegions = anchor.avoided_regions || [];
  if ((anchor.avoided || []).length || avoidedRegions.length) {
    fields.push(el("div", { class: "field" },
      el("label", { for: `${id}-avoided`, text: "Never measured to these places" }),
      el("textarea", { id: `${id}-avoided`, name: "avoided", rows: "3", spellcheck: "false",
                       text: placeEntries(anchor.avoided, avoidedRegions, anchor.exceptions) }),
      el("small", { class: "muted", text: `Found on the web. ${PLACE_LIST_HINT}` }),
    ));
  }
  return fields;
}

function newConditionEditor() {
  const id = `new-condition-${++newConditions}`;
  const block = el("fieldset", { class: "condition-edit" });
  block.append(
    el("div", { class: "field" },
       el("label", { for: id, text: "A new condition" }),
       el("input", { type: "text", id, name: "text", maxlength: "500",
                     placeholder: "For example: towns with at least 100,000 people" }),
       el("small", { class: "muted",
                     text: "Jobcu checks it with your AI, then applies it to the jobs found." })),
    el("button", { type: "button", class: "link", text: "Remove",
                   onclick: () => block.remove() }),
  );
  return block;
}

/** What the person left in the Edit window, in the form Jobcu's engine expects. */
function readConditionEdits() {
  const blocks = [...$("conditions-editor").querySelectorAll(".condition-edit")];
  return blocks
    .map((block) => {
      const field = (name) => block.querySelector(`[name="${name}"]`);
      const original = block.dataset.original === undefined ? null : Number(block.dataset.original);
      const edit = { text: field("text").value, original, use: field("use")?.checked ?? true };
      if (field("towns")) {
        edit.towns = field("towns").value.split(/[,;\n]/).map((t) => t.trim()).filter(Boolean);
      }
      if (field("avoided")) {
        edit.avoided = field("avoided").value.split(/[,;\n]/).map((t) => t.trim()).filter(Boolean);
      }
      // A size is sent only when it was changed, so rounding never counts as a change.
      const size = field("people") || field("share");
      if (size && size.value !== size.dataset.was) {
        const number = Math.max(0, Number(size.value) || 0);
        if (field("people")) edit.min_people = Math.round(number);
        else edit.min_share_of_country = Math.min(number / 100, 1);
      }
      if (field("check_again")) edit.check_again = field("check_again").checked;
      const minutes = field("max_minutes");
      if (minutes && minutes.value !== minutes.dataset.was) {
        edit.max_minutes = Math.min(600, Math.max(1, Math.round(Number(minutes.value) || 1)));
      }
      const km = field("max_km");
      if (km && km.value !== km.dataset.was && Number(km.value) > 0) edit.max_km = Number(km.value);
      const mode = field("travel_mode");
      if (mode && mode.value !== mode.dataset.was) edit.travel_mode = mode.value;
      return edit;
    })
    .filter((edit) => edit.original !== null || edit.text.trim());
}

function setUpConditionActions() {
  async function openRecovery(continuing) {
    setStatus($("retry-checks-status"), "", "");
    const searchId = state.search.id;
    $("retry-checks-dialog").dataset.searchId = searchId;
    $("retry-checks-dialog").dataset.continuing = String(continuing);
    $("retry-checks-title").textContent = continuing ? "Continue saved search" : "Retry incomplete checks";
    $("start-retry-checks").textContent = continuing ? "Continue search" : "Retry checks";
    $("retry-checks-explanation").textContent = continuing
      ? "Continue this interrupted search using its saved candidates and completed evidence. No new jobs are collected. Check service and billing before continuing after an interrupted AI request."
      : "Use the saved jobs to retry missing location facts and uncertain requirements in full ads. Completed evidence is kept when it is still valid. No new jobs are collected.";
    $("start-retry-checks").disabled = true;
    $("retry-checks-summary").textContent = "Checking saved evidence…";
    $("retry-checks-dialog").showModal();
    try {
      const summary = await api(`/api/search/${searchId}/retry-checks`);
      $("retry-checks-summary").textContent = `${summary.saved_candidates} saved candidates; ` +
        `${summary.unchecked_cities} unchecked reference cities; ` +
        `${summary.full_ads} saved full ads needing a fresh requirement comparison; ` +
        `${summary.online_ads} incomplete ad/workplace checks. ` +
        "Job checks wait until hard location conditions pass. Existing limits apply.";
      $("start-retry-checks").disabled = false;
    } catch (error) {
      setStatus($("retry-checks-status"), "problem", error.message);
    }
  }
  $("retry-checks").addEventListener("click", () => openRecovery(false));
  $("location-unchecked-jump").addEventListener("click", () =>
    $("location-unchecked-section").scrollIntoView({ behavior: "smooth", block: "start" }));
  $("resume-search").addEventListener("click", () => openRecovery(true));
  $("close-retry-checks").addEventListener("click", () => $("retry-checks-dialog").close());
  $("start-retry-checks").addEventListener("click", (event) => busy(event.target, async () => {
    try {
      const searchId = $("retry-checks-dialog").dataset.searchId;
      const action = $("retry-checks-dialog").dataset.continuing === "true" ? "resume" : "retry-checks";
      const run = await api(`/api/search/${searchId}/${action}`, { method: "POST" });
      $("retry-checks-dialog").close();
      showSearch(run);
      $("progress-card").scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (error) {
      setStatus($("retry-checks-status"), "problem", error.message);
    }
  }));
  $("close-conditions").addEventListener("click", () => $("conditions-dialog").close());
  $("add-condition").addEventListener("click", () => {
    const block = newConditionEditor();
    $("conditions-editor").append(block);
    block.querySelector("input").focus();
  });
  $("apply-conditions").addEventListener("click", (event) =>
    busy(event.target, async () => {
      setStatus($("conditions-status"), "", "");
      try {
        const run = await api(`/api/search/${state.search.id}/conditions`, {
          method: "POST",
          body: { conditions: readConditionEdits() },
        });
        $("conditions-dialog").close();
        showSearch(run);
        $("progress-card").scrollIntoView({ behavior: "smooth", block: "start" });
      } catch (error) {
        setStatus($("conditions-status"), "problem", error.message);
      }
    }),
  );
}

function setUpDocumentActions() {
  $("close-profile").addEventListener("click", () => $("profile-dialog").close());
  $("reset-profile").addEventListener("click", (event) =>
    busy(event.target, async () => {
      try {
        await api("/api/profile/cache", { method: "DELETE" });
        setStatus($("profile-reset-status"), "okay",
          "Reset. Your next search will read the documents again. Earlier results stay saved.");
      } catch (error) {
        setStatus($("profile-reset-status"), "problem", error.message);
      }
    }),
  );
  $("show-profile").addEventListener("click", (event) =>
    busy(event.target, async () => {
      setStatus($("profile-reset-status"), "", "");
      // After a search, show exactly what that search used. Before one, read the documents now.
      const result = state.search?.result;
      if (result?.profile) {
        $("profile-intro").textContent =
          "This is how the AI read your CV, cover letter and location in your last search. " +
          "Jobcu doesn't judge or change your documents; it only uses this to find and score jobs.";
        const parts = renderProfile(result.profile);
        if (result.location) parts.unshift(...renderLocation(result.location));
        parts.unshift(...renderSearchChoices(state.search.form));
        $("profile-content").replaceChildren(...parts);
        $("profile-dialog").showModal();
        return;
      }
      setStatus($("search-form-status"), "", "Understanding your documents with your AI…");
      try {
        const preview = await api("/api/profile/preview", {
          method: "POST", body: { about_you: $("about-you").value },
        });
        if (preview.error) {
          setStatus($("search-form-status"), "problem", preview.error);
          return;
        }
        setStatus($("search-form-status"), "", "");
        $("profile-content").replaceChildren(...renderProfile(preview.profile));
        $("profile-dialog").showModal();
      } catch (error) {
        setStatus($("search-form-status"), "problem", error.message);
      }
    }),
  );
}

// ---------------------------------------------------------------------------
// Search view: the search form, progress and results
// ---------------------------------------------------------------------------

const JOB_TYPE_LABELS = {
  full_time_permanent: "Full-time permanent",
  fixed_term: "Fixed-term",
  part_time: "Part-time",
  internship_or_working_student: "Internship or working student",
  freelance_or_contract: "Freelance or contract",
};
const STEP_ICONS = { waiting: "○", running: "●", done: "✓", failed: "!", skipped: "–", interrupted: "!" };
const STEP_STATUS_TEXT = {
  waiting: "Waiting", running: "In progress", done: "Completed", failed: "Failed",
  skipped: "Not completed", interrupted: "Stopped before completion",
};
let pollTimer = null;

async function loadSearchForm() {
  const form = await api("/api/search/form");
  $("location-text").value = form.location_text;
  $("about-you").value = form.about_you || "";
  $("posted-within").value = String(form.posted_within_hours);
  $("exclude-remote").checked = form.exclude_remote;
  $("job-types").replaceChildren(
    ...Object.entries(JOB_TYPE_LABELS).map(([value, label]) =>
      el(
        "label",
        { class: "check" },
        el("input", {
          type: "checkbox",
          name: "job-type",
          value,
          checked: form.job_types.includes(value),
        }),
        el("span", { text: label }),
      ),
    ),
  );
  state.budgetForm = JSON.stringify(readSearchForm());
  const current = await api("/api/search/current");
  if (current.search) showSearch(current.search);
  renderChecklist();
}

function readSearchForm() {
  return {
    location_text: $("location-text").value,
    about_you: $("about-you").value,
    posted_within_hours: Number($("posted-within").value),
    job_types: [...document.querySelectorAll('input[name="job-type"]:checked')].map((i) => i.value),
    exclude_remote: $("exclude-remote").checked,
  };
}

function showSearch(search) {
  state.search = search;
  const running = search.status === "running";
  for (const button of document.querySelectorAll("[data-reset]")) button.disabled = running;
  $("progress-card").hidden = false;
  const preliminary = Boolean(running && search.result.jobs?.preliminary);
  $("progress-title").textContent = preliminary
    ? "Waiting to retry refused sites — results found so far are shown below"
    : (search.kind === "resume" ? {
        running: "Continuing your saved search…", finished: "Search finished",
        failed: "The search stopped because of a problem", stopped: "Search stopped",
      } : search.kind === "reapply"
        ? {
            running: "Applying your changes…",
            finished: "Your changes are applied",
            failed: "Your changes couldn't be applied",
            stopped: "Stopped. Your earlier results are unchanged",
          }
        : {
            running: "Searching…",
            finished: "Search finished",
            failed: "The search stopped because of a problem",
            stopped: "Search stopped",
          })[search.status];
  $("stop-search").hidden = !running;
  $("resume-search").hidden = !search.can_resume;
  renderChecklist();

  $("search-steps").replaceChildren(
    ...search.steps.map((step) =>
      el(
        "li",
        { "data-status": step.status },
        el("span", { class: "icon", "aria-hidden": "true", text: STEP_ICONS[step.status] }),
        el("span", { class: "label", text: step.label }),
        el("span", { class: "step-state", text: STEP_STATUS_TEXT[step.status] || "" }),
        step.detail ? el("span", { class: "step-detail", text: step.detail }) : null,
      ),
    ),
  );
  const searchNotes = search.notes || [];
  $("search-notes-box").hidden = !searchNotes.length;
  $("search-notes").replaceChildren(...searchNotes.map((note) => el("li", { text: note })));
  const manage = search.manage_usage;
  $("plan-limit").hidden = !manage;
  if (manage) {
    const plan = manage.includes("claude.ai") ? "Claude"
      : manage.includes("chatgpt.com") ? "ChatGPT"
        : manage.includes("antigravity.google") ? "Gemini" : "";
    $("plan-limit-head").textContent = plan ? `${plan} · Usage limit reached`
      : "Usage limit reached";
    $("plan-limit-text").textContent = search.error || "";
    $("plan-limit-manage").href = manage;
  }
  setStatus($("search-error"), "problem", manage ? "" : search.error || "");

  const question = search.question;
  $("search-question").hidden = !question;
  if (question) {
    $("question-text").textContent = question.message;
    $("question-yes").textContent = question.yes;
    $("question-always").hidden = !question.always;
    $("question-always").textContent = question.always || "";
    $("question-no").textContent = question.no;
  }

  const location = search.result.location;
  if (location) {
    $("understood-as").replaceChildren(
      el("strong", { text: "Understood as: " }),
      document.createTextNode(location.understood_as),
    );
    if (search.can_edit_conditions) {
      $("understood-as").append(el("button", {
        type: "button", class: "link edit-conditions", text: "Edit", onclick: openConditionEditor,
      }));
    }
    const notes = [];
    if (location.edited) {
      const inUse = (location.conditions || []).filter(
        (c) => !c.switched_off && c.status !== "not_checked" && c.kind !== "about_job");
      notes.push("You changed the conditions after this search. They were applied to the jobs it found.");
      if (inUse.length) notes.push(`Conditions now in use: ${inUse.map((c) => `"${c.text}"`).join(", ")}.`);
    }
    const switchedOff = (location.conditions || []).filter((c) => c.switched_off);
    if (switchedOff.length) {
      notes.push(`Switched off by you: ${switchedOff.map((c) => `"${c.text}"`).join(", ")}.`);
    }
    if (location.broad) {
      notes.push("This searches every supported country, so it takes longer and uses more AI.");
    }
    if (location.outside_supported_area.length) {
      notes.push(
        `Not searched (outside the supported countries): ${location.outside_supported_area.join(", ")}`,
      );
    }
    if (location.not_checked_yet.length) {
      notes.push(
        `Not checked: ${location.not_checked_yet.join("; ")}. Jobcu shows these but doesn't filter on them.`,
      );
    }
    const aboutJob = (location.conditions || []).filter(
      (c) => !c.switched_off && c.kind === "about_job");
    if (aboutJob.length) {
      notes.push(
        `Used when scoring (not a place filter): ${aboutJob.map((c) => c.text).join("; ")}.`,
      );
    }
    $("location-notes").replaceChildren(...notes.map((note) => el("li", { text: note })));
  }
  $("show-details").hidden = !search.result.search_words;

  const jobs = search.result.jobs;
  $("results").hidden = !jobs;
  if (jobs) {
    // While polling a running search with preliminary results, avoid rebuilding identical DOM
    // every second so open "Needs checks" or "Left out" sections stay open.
    const jobsKey = running ? `${search.id}:${JSON.stringify(jobs)}` : null;
    if (!running || jobsKey !== state.renderedJobsKey) {
      state.renderedJobsKey = jobsKey;
      renderResults();
    }
  } else {
    state.renderedJobsKey = null;
  }

  // An earlier search is shown as it finished: what can be done applies to the latest one only.
  const latest = !state.latestSearchId || search.id >= state.latestSearchId;
  if (latest) state.latestSearchId = search.id;
  $("past-search-hint").hidden = latest;
  $("past-searches").value = String(search.id);
  if (latest) loadPastSearches(search.id, search.status);

  clearTimeout(pollTimer);
  if (running) pollTimer = setTimeout(pollSearch, 1000);
}

async function pollSearch() {
  try {
    const current = await api("/api/search/current");
    if (current.search) showSearch(current.search);
  } catch {
    pollTimer = setTimeout(pollSearch, 3000);
  }
}

// ---------------------------------------------------------------------------
// Earlier searches: pick one to see its results again
// ---------------------------------------------------------------------------

let pastSearchesFor = "";  // the latest search and its state when the list was last read

function pastSearchLabel(search, latest) {
  const started = new Date(search.started_at);
  const when = Number.isNaN(started.getTime()) ? `Search ${search.id}` : started.toLocaleString(
    undefined, { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const hours = search.posted_within_hours;
  const window = hours
    ? ` · jobs from the past ${hours === 24 ? "day" : hours === 168 ? "week" : `${hours} hours`}`
    : "";
  const ended = { running: " · running", stopped: " · stopped", failed: " · stopped by a problem" };
  return `${when}${window}${ended[search.status] || ""}${latest ? " (latest)" : ""}`;
}

// The list is read again only when the latest search or its state changes, never while polling.
async function loadPastSearches(latestId, latestStatus) {
  const key = `${latestId}:${latestStatus}`;
  if (key === pastSearchesFor) return;
  pastSearchesFor = key;
  let kept = [];
  try {
    kept = (await api("/api/searches")).searches;
  } catch {
    pastSearchesFor = "";
    return;
  }
  // A running search keeps its results only when it ends: it is listed from the page meanwhile.
  if (latestStatus === "running" && state.search && !kept.some((s) => s.id === latestId)) {
    kept.unshift({ id: latestId, started_at: state.search.started_at, status: "running",
                   posted_within_hours: state.search.form?.posted_within_hours });
  }
  const select = $("past-searches");
  select.replaceChildren(...kept.map((search, index) =>
    el("option", { value: String(search.id), text: pastSearchLabel(search, index === 0) })));
  $("past-searches-field").hidden = kept.length < 2;
  if (state.search) select.value = String(state.search.id);
  select.disabled = latestStatus === "running";
}

async function showKeptSearch(searchId) {
  if (view.list !== "results") await switchList("results");
  const { search } = await api(`/api/search/${searchId}`);
  if (search) showSearch(search);
}

// ---------------------------------------------------------------------------
// Results: job cards
// ---------------------------------------------------------------------------

const view = { list: "results", sort: "score", showHidden: false, marked: [] };
// The scoring rubric's parts and their maximum points (scoring.py; a test keeps them in step).
const SCORE_PARTS = [
  ["role_and_skills", "Role & skills", 40],
  ["seniority", "Seniority", 20],
  ["languages", "Languages", 15],
  ["hard_requirements", "Requirements", 15],
  ["location_and_preferences", "Location & wishes", 10],
];

const WORK_MODES = { remote: "Remote", hybrid: "Hybrid", on_site: "On-site" };

// The exact hours "Posted within" covered, so the window is never a guess: 24 hours from Tuesday
// 23:07 reach Wednesday 23:07, across two calendar days.
function postedWindow(search) {
  const hours = search.form?.posted_within_hours;
  const started = search.started_at ? new Date(search.started_at) : null;
  if (!hours || !started || Number.isNaN(started.getTime())) return "";
  const from = new Date(started.getTime() - hours * 3600 * 1000);
  const when = (date) => date.toLocaleString(undefined, {
    weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
  });
  return ` · ads posted from ${when(from)} to ${when(started)}`;
}

// A score from which the role is the person's own kind and most else fits (scoring.py caps a
// related role at 60).
const STRONG_MATCH = 70;

function renderResults() {
  const jobs = state.search.result.jobs;
  $("retry-checks").hidden = !state.search.can_edit_conditions || Boolean(jobs.preliminary);
  const pendingLocation = jobs.location_unchecked || [];
  const shown = jobs.cards.length + jobs.date_unknown.length + pendingLocation.length;
  const newCount = jobs.new_count;
  $("results-summary").textContent =
    `${shown} ${shown === 1 ? "job" : "jobs"} found` +
    (newCount ? `, ${newCount} new since your last search` : "") +
    (jobs.counts.from_earlier ? `, ${jobs.counts.from_earlier} from earlier searches` : "") +
    postedWindow(state.search) +
    (jobs.preliminary ? " (so far — still retrying refused sites)" : "");

  const dismissedNow = [...jobs.cards, ...jobs.date_unknown, ...pendingLocation]
    .filter((c) => c.state.dismissed);
  const hiddenCount = jobs.hidden.length + dismissedNow.length;
  $("show-hidden-label").textContent = hiddenCount ? `Show hidden (${hiddenCount})` : "Show hidden";

  $("location-unchecked-hint").hidden = true;
  if (view.list !== "results") {
    $("date-unknown-section").hidden = true;
    $("location-unchecked-section").hidden = true;
    const cards = view.marked.filter((c) => view.showHidden || !c.state.dismissed);
    fillList($("job-list"), cards, `No ${view.list} jobs yet.`);
    return;
  }
  const visible = (cards) => cards.filter((c) => view.showHidden || !c.state.dismissed);
  let main = visible(jobs.cards);
  if (view.showHidden) main = main.concat(jobs.hidden);
  fillList($("job-list"), sortCards(main), "No jobs to show for this search.");
  const unknown = visible(jobs.date_unknown);
  $("date-unknown-section").hidden = !unknown.length;
  fillList($("date-unknown-list"), sortCards(unknown), "");
  const pending = visible(pendingLocation);
  $("location-unchecked-section").hidden = !pending.length;
  fillList($("location-unchecked-list"), sortCards(pending), "");
  // Strong matches waiting for a place check sit below the whole list (search 17's best-scored
  // job, 91, gave no town): point to them from the top.
  const strong = pending.filter((c) => c.score !== null && c.score >= STRONG_MATCH);
  $("location-unchecked-hint").hidden = !strong.length;
  if (strong.length) {
    const best = Math.max(...strong.map((c) => c.score));
    $("location-unchecked-jump").textContent = strong.length === 1
      ? `1 strong match (${best}) is waiting for you to check its place`
      : `${strong.length} strong matches (best ${best}) are waiting for you to check their places`;
  }

  const ruledOut = jobs.ruled_out_by_conditions || [];
  $("ruled-out-section").hidden = !ruledOut.length;
  const counts = state.search.result.jobs.counts || {};
  const total = (counts.left_out || []).find((r) =>
    r.reason.startsWith("The place doesn't fit"))?.count || ruledOut.length;
  $("ruled-out-summary").textContent =
    `Left out by your conditions (${total}${ruledOut.length < total ? `, showing ${ruledOut.length}` : ""})`;
  fillList($("ruled-out-list"), ruledOut, "");
}

function sortCards(cards) {
  const time = (c) => (c.posted_at ? Date.parse(c.posted_at) : 0);
  const copy = [...cards];
  if (view.sort === "newest") return copy.sort((a, b) => time(b) - time(a));
  return copy.sort((a, b) => (b.score ?? -1) - (a.score ?? -1)
    || weakestFit(b) - weakestFit(a) || time(b) - time(a));
}

function weakestFit(card) {
  const parts = card.parts || {};
  if (!SCORE_PARTS.every(([name]) => Number.isFinite(parts[name]))) return 0;
  return Math.min(...SCORE_PARTS.map(([name, , maximum]) => parts[name] / maximum));
}

function fillList(container, cards, emptyText) {
  if (!cards.length) {
    container.replaceChildren(emptyText ? el("div", { class: "card empty", text: emptyText }) : "");
    return;
  }
  container.replaceChildren(...cards.map(renderCard));
}

function safeUrl(url) {
  try {
    const parsed = new URL(url);
    return ["http:", "https:"].includes(parsed.protocol) ? parsed.href : null;
  } catch {
    return null;
  }
}

// The employer's own page opens as it is. Another site's link goes through Jobcu, which sends the
// click on to the page that takes applications when that page only passes people on.
function jobLink(card, link) {
  const safe = safeUrl(link.url);
  return safe && card.job_id && !link.direct
    ? `/api/jobs/${card.job_id}/open?url=${encodeURIComponent(link.url)}` : safe;
}

function postedLabel(card) {
  if (card.first_posted_at) {
    const first = new Date(card.first_posted_at);
    const now = new Date();
    const days = Math.max(0, Math.round(
      (Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()) -
        Date.UTC(first.getUTCFullYear(), first.getUTCMonth(), first.getUTCDate())) /
        86400000,
    ));
    const day = first.toLocaleDateString(undefined, { day: "numeric", month: "long" });
    const age = days <= 0 ? "today" : days === 1 ? "1 day ago" : `${days} days ago`;
    const listed = card.posted_at ? `re-listed ${postedLabelRaw(card).replace(/^posted /, "")}` : "";
    return [`employer posted ${age} (${day})`, listed].filter(Boolean).join(" · ");
  }
  return postedLabelRaw(card);
}

function postedLabelRaw(card) {
  if (!card.posted_at) return "posting date unknown";
  const posted = new Date(card.posted_at);
  const now = new Date();
  if (card.date_precision === "day") {
    const days = Math.round(
      (Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()) -
        Date.UTC(posted.getUTCFullYear(), posted.getUTCMonth(), posted.getUTCDate())) /
        86400000,
    );
    if (days <= 0) return "posted today";
    if (days === 1) return "posted yesterday";
    return `posted ${days} days ago`;
  }
  const hours = Math.max(0, Math.round((now - posted) / 3600000));
  if (hours < 1) return "posted within the last hour";
  if (hours < 48) return `posted ${hours} ${hours === 1 ? "hour" : "hours"} ago`;
  return `posted ${Math.round(hours / 24)} days ago`;
}

// When applications close, if the job site says (public-sector and school jobs usually do).
function closingLabel(card) {
  if (!card.closes_at) return null;
  const closes = new Date(card.closes_at);
  const day = closes.toLocaleDateString(undefined, { day: "numeric", month: "long" });
  const hoursLeft = (closes - new Date()) / 3600000;
  return hoursLeft < 48 ? `apply by ${day} (closes soon)` : `apply by ${day}`;
}

// An old ad posted again looks fresh: say when Jobcu first showed this job. A job shown a week
// or more before and really posted again now is listed on purpose, with its earlier score. One
// never shown, which the employer's own site lists from before, shows its real employer date in
// postedLabel above.
function repostLabel(card) {
  if (card.first_posted_at) return null;
  const when = card.first_seen_at;
  if (!when) return null;
  const day = new Date(when).toLocaleDateString(undefined, {
    day: "numeric", month: "long",
  });
  return card.reposted ? `reposted, first seen ${day}` : `first seen by Jobcu on ${day}`;
}

function renderCard(card) {
  const band = card.score === null ? "" : card.score >= 75 ? "high" : card.score >= 50 ? "mid" : "";
  const title = el("h3", { class: "job-title" }, document.createTextNode(card.title));
  if (card.is_new && !card.first_posted_at && view.list === "results") {
    title.append(el("span", { class: "badge new", text: "New" }));
  }
  if (card.earlier_search && view.list === "results") {
    title.append(el("span", { class: "badge", text: "Seen before" }));
    if (card.window_time_uncertain) {
      title.append(el("span", { class: "badge", text: "Posting time unknown" }));
    }
  }
  if (card.state.applied) title.append(el("span", { class: "badge applied", text: "Applied" }));
  else if (card.state.saved) title.append(el("span", { class: "badge saved", text: "Saved" }));
  if (card.possible_duplicate_of) {
    title.append(el("span", { class: "badge", text: "Possible duplicate" }));
  }
  if (card.reposted) title.append(el("span", { class: "badge", text: "Reposted" }));

  const types = card.job_types.length
    ? card.job_types.map((t) => JOB_TYPE_LABELS[t]).join(" or ")
    : "Type unclear";
  const how = card.location_from_ad_text ? " (from the ad text)"
    : card.location_found_online ? " (found online)" : "";
  const where = card.location ? `${card.location}${how}` : "Location not stated";
  // One ad listed for several places is a card per place (the conditions about places differ).
  const elsewhere = (card.same_ad_in || []).length
    ? `same ad also for ${card.same_ad_in.join("; ")}` : "";
  const meta = [where, elsewhere, WORK_MODES[card.work_mode], types, postedLabel(card),
    repostLabel(card), closingLabel(card), card.salary].filter(Boolean).join(" · ");
  // Recruiters offering what may be one client's vacancy (pipeline.same_vacancy_posters).
  const posters = card.same_vacancy_posters || [];
  const sameVacancy = posters.length
    ? el("p", { class: "muted", text: `Also posted the same day for this place by ${
      posters.length === 1 ? posters[0] : `${posters.length} others (${posters.join(", ")})`}: `
      + "it may be one employer's vacancy offered by several recruiters. Apply only once." })
    : null;

  // How the score adds up, so two jobs a point apart can be told apart (scoring.py's rubric).
  const parts = card.parts
    ? el("p", { class: "muted job-parts", text: SCORE_PARTS
        .filter(([key]) => card.parts[key] !== undefined)
        .map(([key, label, most]) => `${label} ${card.parts[key]}/${most}`).join(" · ") })
    : null;

  const checks = el("p", { class: "job-checks" });
  const missing = new Set();
  const addCheck = (text, statusClass) => {
    if (["check-unclear", "check-estimate"].includes(statusClass)) missing.add(text);
    else checks.append(el("span", { class: statusClass, text }));
  };
  for (const check of card.location_checks) {
    const statusClass = {
      verified: "check-verified",
      unclear: "check-unclear",
      fails: "check-fails",
    }[check.status] || "check-estimate";
    const how = {
      "AI estimate": "AI estimate — please check",
      "Changed by you": "your change",
    }[check.source] || `verified: ${check.source}`;
    // What was found for this job, such as "Munich, 17 min by public transport".
    const what = check.detail ? `${check.label.replace(/\.$/, "")} — ${check.detail}` : check.label;
    const uncertainty = check.source === "AI estimate" ? "AI estimate" : "partly checked";
    const label = check.whole_sentence
      ? check.label
      : check.status === "fails"
        ? `Doesn't fit: ${what}${check.source === "AI estimate" ? " (AI estimate — please check)" : ""}`
        : check.status === "verified" && check.source
          ? `${what} (${how})`
          : check.status === "unclear"
            ? `${what} — couldn't be fully checked for this job`
            : `${what} (${uncertainty} — please check)`;
    addCheck(label, statusClass);
    if (check.note) addCheck(check.note, "check-estimate");
  }
  // Old saved cards have plain notes. A completed research note is information,
  // while requirement/language uncertainty stays in Needs checks.
  const onlineNote = "Online evidence used to check requirements";
  const legacyOnlineNote = "Languages, experience and other requirements read from the full ad online";
  const scoreChecks = card.score_checks || (card.score_notes || []).map((text) => ({
    text: text === legacyOnlineNote ? onlineNote : text,
    status: [onlineNote, legacyOnlineNote].includes(text) ? "info" : "unclear",
  }));
  for (const check of scoreChecks) {
    addCheck(check.text, check.status === "info" ? "check-info" : "check-unclear");
  }
  if (card.summary_only && card.score !== null) {
    missing.add("Scored from a short summary of the ad");
  }
  const needsChecks = missing.size ? el("details", { class: "job-needs-checks" },
    el("summary", { text: "Needs checks" }),
    el("ul", {}, ...[...missing].map((text) => el("li", { text })))) : null;

  // A limit holds the score below what the parts add up to (scoring.py). One above that total
  // changes nothing and isn't shown.
  const limits = holdingLimits(card);
  const limit = limits.length
    ? el("p", { class: "job-limit", text:
        `Maximum ${Math.min(...limits.map((l) => l.at))}; parts total ${partsTotal(card)}: ` +
        limits.map((l) => `${l.why} (maximum ${l.at})`).join(" · ") })
    : null;
  const deductions = (card.deductions || []).map((d) =>
    el("p", { class: "job-limit", text: `−${d.points} points: ${d.why}` }));

  const link = jobLink(card, card.main_link);
  const actions = el(
    "div",
    { class: "job-actions" },
    link
      ? el("a", {
          class: "button",
          href: link,
          target: "_blank",
          rel: "noopener noreferrer",
          text: `Open job (${card.main_link.source})`,
        })
      : card.application_link_unavailable
        ? el("span", { class: "muted", text: "Application link excluded" }) : null,
  );
  const also = card.also_on
    .map((copy) => ({ ...copy, url: jobLink(card, copy) }))
    .filter((copy) => copy.url);
  if (card.application_destination_unverified) {
    actions.append(el("span", { class: "muted", text:
      "Adzuna opens another job site; destination not verified" }));
  }
  if (also.length) {
    const span = el("span", { class: "also-on", text: "Also on: " });
    also.forEach((copy, i) => {
      if (i) span.append(", ");
      span.append(el("a", { href: copy.url, target: "_blank", rel: "noopener noreferrer", text: copy.source }));
    });
    actions.append(span);
  }
  if (card.job_id && (link || also.length)) {
    actions.append(el("button", {
      type: "button", class: "link", text: "Application link problem",
      onclick: () => openApplicationLinks(card),
    }));
  }
  actions.append(el("span", { class: "spacer" }));
  if (card.job_id) {
    actions.append(
      stateButton(card, "saved", card.state.saved ? "Saved" : "Save"),
      stateButton(card, "applied", "Applied"),
      stateButton(card, "dismissed", card.state.dismissed ? "Undo Not interested" : "Not interested"),
    );
  }

  return el(
    "article",
    { class: `job-card${card.state.dismissed ? " is-hidden" : ""}` },
    el(
      "div",
      { class: `score ${band}`, title: scoreTooltip(card) },
      document.createTextNode(card.score === null ? "–" : String(card.score)),
      el("small", {
        text: card.score === null ? "not scored" : card.location_pending ? "job fit" : "match",
      }),
    ),
    el(
      "div",
      { class: "job-body" },
      title,
      el("p", { class: "job-company", text: card.company || "Company not stated" }),
      el("p", { class: "job-meta", text: meta }),
      sameVacancy,
      card.reasons.length ? el("p", { class: "job-reasons", text: card.reasons.join(" · ") }) : null,
      parts,
      limit,
      ...deductions,
      checks.childNodes.length ? checks : null,
      needsChecks,
      actions,
    ),
  );
}

function partsTotal(card) {
  return Object.values(card.parts || {}).reduce((a, b) => a + b, 0);
}

/** The limits that hold this card's score down: those below what its parts add up to. */
function holdingLimits(card) {
  if (!card.parts) return [];
  const total = partsTotal(card);
  return (card.limits || []).filter((l) => l.at < total);
}

function scoreTooltip(card) {
  if (!card.parts) return "Not scored";
  const lines = SCORE_PARTS.filter(([key]) => card.parts[key] !== undefined)
    .map(([key, label, most]) => `${label}: ${card.parts[key]} of ${most}`);
  const limits = holdingLimits(card);
  if (limits.length) {
    lines.push(`Maximum ${Math.min(...limits.map((l) => l.at))}`);
  }
  for (const deduction of card.deductions || []) {
    lines.push(`−${deduction.points} points: ${deduction.why}`);
  }
  return lines.join("\n");
}

function stateButton(card, name, label) {
  return el("button", {
    type: "button",
    class: "secondary",
    "aria-pressed": String(Boolean(card.state[name])),
    text: label,
    onclick: async (event) => {
      await busy(event.target, async () => {
        const body = { [name]: !card.state[name] };
        const result = await api(`/api/jobs/${card.job_id}/state`, { method: "POST", body });
        updateCardState(card.job_id, result.state);
        renderResults();
      });
    },
  });
}

function updateCardState(jobId, newState) {
  const jobs = state.search?.result?.jobs;
  const lists = jobs ? [jobs.cards, jobs.date_unknown, jobs.hidden,
    jobs.location_unchecked || []] : [];
  for (const list of [...lists, view.marked]) {
    for (const card of list) if (card.job_id === jobId) card.state = newState;
  }
}

async function switchList(list) {
  view.list = list;
  for (const button of document.querySelectorAll("[data-list]")) {
    button.setAttribute("aria-pressed", String(button.dataset.list === list));
  }
  view.marked = list === "results" ? [] : (await api(`/api/jobs/marked/${list}`)).cards;
  renderResults();
}

async function refreshApplicationLinks() {
  const current = await api("/api/search/current");
  if (view.list !== "results") {
    view.marked = (await api(`/api/jobs/marked/${view.list}`)).cards;
  }
  if (current.search) showSearch(current.search);
}

async function loadApplicationLinkReports() {
  const { links, evidence = [] } = await api("/api/applications/excluded");
  $("application-link-reports").replaceChildren(
    ...(links.length ? links.map((report) => el("div", { class: "card" },
      el("strong", { text: report.title }),
      el("p", { class: "muted", text: `${report.source} · ${new URL(report.url).hostname}` }),
      el("button", { type: "button", class: "secondary", text: "Undo exclusion",
        onclick: async (event) => {
          await busy(event.target, async () => {
            try {
              await api(`/api/applications/excluded/${report.id}`, { method: "DELETE" });
              await loadApplicationLinkReports();
              await refreshApplicationLinks();
              setStatus($("application-links-status"), "success", "The link is allowed again.");
            } catch (error) {
              setStatus($("application-links-status"), "problem", error.message);
            }
          });
        },
      }),
    )) : [el("p", { class: "muted", text: "You haven't excluded any links." })]),
  );
  if (evidence.length) {
    if (!links.length) $("application-link-reports").replaceChildren();
    $("application-link-reports").append(...evidence.map((report) => el("div", { class: "card" },
      el("strong", { text: report.title }),
      el("p", { text: report.kind === "closed" ? "The original confirms this job is closed." :
        `The original existed by ${formatDate(report.value)}.` }),
      el("p", { class: "muted", text: report.note }),
      ...(safeUrl(report.source_url) ? [el("a", { href: report.source_url, target: "_blank",
        rel: "noopener noreferrer", text: "Original evidence" })] : []),
      el("button", { type: "button", class: "secondary", text: "Undo evidence exclusion",
        onclick: async (event) => busy(event.target, async () => {
          try {
            await api(`/api/jobs/evidence/${report.id}`, { method: "DELETE" });
            await loadApplicationLinkReports();
            await refreshApplicationLinks();
            setStatus($("application-links-status"), "success",
              "Evidence removed. Other search rules still apply.");
          } catch (error) {
            setStatus($("application-links-status"), "problem", error.message);
          }
        }),
      }),
    )));
  }
}

async function openApplicationLinks(card = null) {
  setStatus($("application-links-status"), "", "");
  $("application-link-choices").replaceChildren();
  $("application-link-reports").replaceChildren();
  $("application-links-dialog").showModal();
  if (card) {
    const seen = new Set();
    const links = [card.main_link, ...card.also_on].filter((link) => {
      if (!safeUrl(link.url) || seen.has(link.url)) return false;
      seen.add(link.url);
      return true;
    });
    $("application-link-choices").append(
      el("h3", { text: card.title }),
      ...links.map((link) => el("div", { class: "card" },
        el("p", { text: `${link.source} · ${new URL(link.url).hostname}` }),
        el("button", { type: "button", class: "secondary", text: `Exclude ${link.source} link`,
          onclick: async (event) => {
            await busy(event.target, async () => {
              try {
                await api(`/api/jobs/${card.job_id}/application-link`, {
                  method: "POST", body: { url: link.url },
                });
                event.target.closest(".card").remove();
                await loadApplicationLinkReports();
                await refreshApplicationLinks();
                setStatus($("application-links-status"), "success",
                  "The link is excluded. You can undo it below.");
              } catch (error) {
                setStatus($("application-links-status"), "problem", error.message);
              }
            });
          },
        }),
      )),
    );
  }
  try {
    await loadApplicationLinkReports();
  } catch (error) {
    setStatus($("application-links-status"), "problem", error.message);
  }
}

// ---------------------------------------------------------------------------
// Search details
// ---------------------------------------------------------------------------

function renderDetails(search) {
  const result = search.result;
  const section = (title, ...content) =>
    el("section", { class: "profile-section" }, el("h3", { text: title }), ...content);
  const parts = [];
  if (search.steps.some((step) => step.elapsed_seconds !== undefined)) {
    parts.push(section("Time by step", el("ul", {}, ...search.steps.map((step) =>
      el("li", { text: `${step.label}: ${Math.round(step.elapsed_seconds || 0)} seconds` }))),
      el("p", { class: "muted", text:
        `Includes ${Math.round(search.waiting_seconds || 0)} seconds waiting for your answers.` })));
  }
  const jobs = result.jobs;
  if (jobs) {
    const row = (cells, header = false) =>
      el("tr", {}, ...cells.map((cell, i) =>
        el(header ? "th" : "td", { class: i > 1 ? "number" : "", text: String(cell) })));
    const statusText = { ok: "Worked", partial: "Partly", failed: "Failed", unavailable: "Unavailable", skipped: "Not used" };
    parts.push(
      section(
        "Job sources",
        el(
          "table",
          { class: "data-table" },
          row(["Source", "Status", "Ads found", "Only here", "Requests"], true),
          ...jobs.sources.map((s) =>
            row([s.name, statusText[s.status] + (s.message ? ` — ${s.message}` : ""), s.jobs_found, s.unique, s.requests]),
          ),
        ),
      ),
    );
    const c = jobs.counts;
    const titles = result.career_titles;
    const funnel = [
      `${c.ads_found} job ads found`,
      titles?.unrelated_ads
        ? `${titles.unrelated_ads} left out by the early check of employer titles as clearly unrelated`
        : null,
      `${c.different_jobs} different jobs after ${titles ? "checking extra titles and " : ""}removing duplicates`,
      c.historical_copies_combined
        ? `${c.historical_copies_combined} duplicate cards combined from saved history` : null,
      ...c.left_out.map((item) => item.reason === "Shown in an earlier search already"
        ? `${item.count} previously assessed, so no repeat scoring`
        : `${item.count} left out: ${item.reason}`),
      c.from_earlier ? `${c.from_earlier} included from earlier searches within this window` : null,
      `${c.unrelated} left out as clearly unrelated to what you're looking for`,
      c.not_scored ? `${c.not_scored} not scored yet (scoring limit or an AI problem)` : null,
      c.location_unchecked ? `${c.location_unchecked} waiting for location evidence` : null,
      `${c.shown} shown`,
    ].filter(Boolean);
    const unrelated = el(
      "details",
      { class: "advanced" },
      el("summary", { text: "See the titles left out as clearly unrelated" }),
      el("ul", {}, ...c.unrelated_titles.map((t) => el("li", { text: t }))),
    );
    parts.push(section("What happened to the jobs", el("ul", {}, ...funnel.map((t) => el("li", { text: t }))),
      c.unrelated ? unrelated : null));
    if (titles) {
      const early = el("details", { class: "advanced" },
        el("summary", { text: "See the extra employer titles left out early" }),
        el("ul", {}, ...(titles.left_out || []).map((job) =>
          el("li", { text: `${job.title}${job.company ? ` — ${job.company}` : ""}` }))));
      parts.push(section("Extra employer titles",
        el("p", { text: `${titles.reviewed} checked; ${titles.unrelated} clearly unrelated; ` +
          `${titles.unreviewed} unreviewed and kept for normal matching.` }),
        titles.unreviewed ? el("p", { class: "muted", text:
          "Unreviewed means the early check did not decide. It is not evidence of a fit. " +
          "These jobs still go through normal matching and your existing limits." }) : null,
        titles.unrelated_ads ? early : null));
    }
  }
  parts.push(section("Countries searched", el("p", { text: (result.country_names || []).join(", ") })));
  for (const language of result.languages || []) {
    const words = result.search_words.filter((w) => w.language === language.code);
    const titles = words.filter((w) => w.kind === "job_title").map((w) => w.text);
    const fields = words.filter((w) => w.kind === "field_or_skill").map((w) => w.text);
    parts.push(
      section(
        `Search words in ${language.name}`,
        el("p", { class: "muted", text: "Job titles" }),
        el("ul", { class: "chips" }, ...titles.map((t) => el("li", { text: t }))),
        el("p", { class: "muted term-group", text: "Fields and skills" }),
        el("ul", { class: "chips" }, ...fields.map((t) => el("li", { text: t }))),
      ),
    );
  }
  const found = result.employers;
  if (found && found.new && found.new.length) {
    parts.push(
      section(
        "Employers your AI found this time",
        el("p", {
          class: "muted",
          text: "Their own job lists are read in this search and the ones after it.",
        }),
        el("ul", { class: "chips" }, ...found.new.map((name) => el("li", { text: name }))),
      ),
    );
  }
  const usage = result.usage || {};
  const stepNames = {
    profile: "Understanding your profile",
    location: "Understanding the location",
    search_words: "Preparing search words",
    employers: "Finding employers for your kind of work",
    quick_pass: "Quick relevance check",
    scoring: "Scoring jobs",
    job_places: "Checking the best jobs online",
  };
  // What a step cost by the prices in Settings; searches kept before this existed show none.
  const priced = (used) => used.cost == null ? "" :
    `, about ${used.cost.toFixed(2)} ${used.currency}${used.cost_complete ? "" : " or more"}`;
  const rows = Object.entries(usage).map(([step, used]) =>
    el("li", {
      text: `${stepNames[step] || step}: ${used.input_tokens.toLocaleString()} tokens in, ${used.output_tokens.toLocaleString()} tokens out` +
        // Searches the provider bills; searches kept before this count existed show none.
        (used.billed_web_searches ? `, ${used.billed_web_searches.toLocaleString()} web ${used.billed_web_searches === 1 ? "search" : "searches"}` : "") +
        priced(used) +
        (used.unreported_requests ? `; ${used.unreported_requests} request(s) have incomplete usage` : ""),
    }),
  );
  const costs = Object.values(usage).filter((used) => used.cost != null);
  const currencies = new Set(costs.map((used) => used.currency));
  if (costs.length && currencies.size === 1) {
    const total = costs.reduce((sum, used) => sum + used.cost, 0);
    const complete = costs.length === Object.keys(usage).length &&
      costs.every((used) => used.cost_complete);
    rows.push(el("li", {
      text: `In all: about ${total.toFixed(2)} ${[...currencies][0]}${complete ? "" : " or more"}`,
    }));
  }
  if (rows.length) {
    parts.push(
      section(
        "AI use in this search",
        el("p", {
          class: "muted",
          text: "Tokens are the pieces of text the AI reads and writes. Output includes thinking. Costs are estimates from the prices in Settings; failed requests can add charges, and the provider's bill is the reference.",
        }),
        el("ul", {}, ...rows),
      ),
    );
  }
  return parts;
}

function setUpSearchActions() {
  $("search-form").addEventListener("input", renderChecklist);
  $("search-form").addEventListener("change", renderChecklist);
  $("search-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if ($("start-search").disabled) return;
    const form = readSearchForm();
    if (!form.job_types.length) {
      setStatus($("search-form-status"), "problem", "Please tick at least one job type.");
      return;
    }
    setStatus($("search-form-status"), "", "");
    await busy($("start-search"), async () => {
      try {
        if (view.list !== "results") await switchList("results");
        showSearch(await api("/api/search", { method: "POST", body: form }));
      } catch (error) {
        setStatus($("search-form-status"), "problem", error.message);
        await loadUsage();
      }
    });
    renderChecklist();
  });
  $("past-searches").addEventListener("change", (event) => {
    showKeptSearch(event.target.value).catch((error) => {
      setStatus($("search-error"), "problem", error.message);
    });
  });
  $("stop-search").addEventListener("click", async () => {
    if (state.search) await api(`/api/search/${state.search.id}/stop`, { method: "POST" });
  });
  for (const [id, yes, always] of [
    ["question-yes", true, false],
    ["question-always", true, true],
    ["question-no", false, false],
  ]) {
    $(id).addEventListener("click", async () => {
      if (!state.search) return;
      $("search-question").hidden = true;
      await api(`/api/search/${state.search.id}/answer`, {
        method: "POST",
        body: { yes, always },
      });
    });
  }
  $("show-details").addEventListener("click", () => {
    if (!state.search) return;
    $("details-content").replaceChildren(...renderDetails(state.search));
    $("details-dialog").showModal();
  });
  $("close-details").addEventListener("click", () => $("details-dialog").close());
  $("excluded-application-links").addEventListener("click", () => openApplicationLinks());
  $("close-application-links").addEventListener("click", () => $("application-links-dialog").close());
  $("sort-order").addEventListener("change", (event) => {
    view.sort = event.target.value;
    renderResults();
  });
  $("show-hidden").addEventListener("change", (event) => {
    view.showHidden = event.target.checked;
    renderResults();
  });
  for (const button of document.querySelectorAll("[data-list]")) {
    button.addEventListener("click", () => switchList(button.dataset.list));
  }
}

// ---------------------------------------------------------------------------
// Settings view
// ---------------------------------------------------------------------------

async function loadSettings() {
  state.settings = await api("/api/settings");
  state.provider = state.settings.ai.provider;
  renderProviderOptions();
  renderResearchOptions();
  renderProviderDetails();
  const keyStatuses = [...state.settings.job_site_keys, ...state.settings.travel_keys];
  for (const row of document.querySelectorAll("[data-key-name]")) {
    const status = keyStatuses.find((k) => k.name === row.dataset.keyName);
    renderKeyRow(row, status, status.label);
  }
  for (const link of document.querySelectorAll("[data-key-page]")) {
    const status = keyStatuses.find((k) => k.name === link.dataset.keyPage);
    if (status?.key_page) link.href = status.key_page;
  }
  renderChecklist();
  if (state.usage) renderUsage();  // plan rows read the provider list
}

function renderProviderOptions() {
  $("provider-options").replaceChildren(
    ...state.settings.providers.map((provider) =>
      el(
        "label",
        { class: "provider-option" },
        el("input", {
          type: "radio",
          name: "provider",
          value: provider.id,
          checked: provider.id === state.provider,
          onchange: () => {
            state.provider = provider.id;
            renderProviderDetails();
          },
        }),
        el("span", { text: provider.name }),
      ),
    ),
  );
}

function currentProvider() {
  return state.settings.providers.find((p) => p.id === state.provider);
}

const EFFORTS = [
  ["low", "Low: quicker, uses less"],
  ["medium", "Medium: Jobcu's default"],
  ["high", "High: slower, uses more"],
];

/** Shows a saved effort; a level the list doesn't offer stays as saved until changed. */
function renderEffort(select, saved) {
  const options = EFFORTS.map(([value, text]) => el("option", { value, text }));
  if (!EFFORTS.some(([value]) => value === saved)) {
    options.unshift(el("option", {
      value: saved || "",
      text: saved ? `${saved} (as saved)` : "The provider's own default",
    }));
  }
  select.replaceChildren(...options);
  select.value = saved || "";
}

function renderProviderDetails() {
  const provider = currentProvider();
  $("provider-details").hidden = !provider;
  if (!provider) return;
  // Model names belong to one provider, so switching provider starts empty.
  const saved = state.settings.ai;
  $("request-recovery").checked = Boolean(saved.recover_interrupted_requests);
  $("flex-processing").checked = Boolean(saved.flex_processing);
  // How much the AI thinks belongs to the setup, not to one provider: it stays when switching.
  renderEffort($("scoring-effort"), saved.scoring_effort);
  renderEffort($("reasoning-effort"), saved.reasoning_effort);
  const same = provider.id === saved.provider;
  $("model").value = same ? saved.model : "";
  $("reasoning-model").value = same ? saved.reasoning_model : "";
  $("base-url").value = same ? saved.base_url : "";
  $("compatible-protocol").value = same ? saved.compatible_protocol : "chat_completions";
  $("compatible-reasoning").value = same ? saved.compatible_reasoning : "effort";
  $("compatible-medium").value = same ? saved.compatible_medium : "medium";
  $("custom-api-fields").hidden = !provider.needs_base_url;
  $("advanced-ai-label").textContent = provider.needs_base_url
    ? "API format and advanced settings" : "Advanced AI settings (optional)";
  // Custom formats are part of setup; native one-model setups need no advanced choices.
  $("advanced-ai").open = provider.needs_base_url;
  renderCustomReasoning();
  $("model-list").replaceChildren();
  $("model-list-status").textContent = "";
  setStatus($("ai-status"), "", "");

  $("key-page-line").hidden = !provider.key_page;
  if (provider.key_page) $("key-page-link").href = provider.key_page;
  $("base-url-field").hidden = !provider.needs_base_url;
  $("ai-key-label").textContent = provider.key_optional
    ? "API key (only if the provider needs one)"
    : "API key";
  $("model-hint").hidden = !provider.model_hint;
  $("model-hint").textContent = provider.model_hint;
  $("ai-key-field").hidden = Boolean(provider.plan);
  $("chatgpt-plan").hidden = provider.id !== "chatgpt";
  $("claude-plan").hidden = provider.id !== "claude";
  $("gemini-plan").hidden = provider.id !== "gemini_plan";
  // On a plan, online research uses the plan too: never a paid key beside it.
  $("research-provider-field").hidden = Boolean(provider.plan);
  if (provider.plan) {
    $("research-provider").value = "";
    renderResearchDetails();
  } else if (!$("research-provider").value && state.settings.ai.research_provider) {
    $("research-provider").value = state.settings.ai.research_provider;
    $("research-model").value = state.settings.ai.research_model || "";
    renderResearchDetails();
  }
  renderChatGPT();
  renderClaude();
  renderGeminiPlan();
  if (provider.id === "claude" && !state.settings.claude?.checked) checkClaude(false);
  if (provider.id === "gemini_plan" && !state.settings.gemini_plan?.checked) {
    checkGeminiPlan(false);
  }
  renderKeyRow($("ai-key-row"), provider.key, $("ai-key-label").textContent);
  renderAiWebHint();
}

/** The ChatGPT plan sign-in, following OpenAI's guidelines for apps using a ChatGPT plan. */
function renderChatGPT() {
  const account = state.settings.chatgpt;
  for (const link of document.querySelectorAll("[data-chatgpt-usage]")) {
    link.href = account.usage_page;
  }
  for (const link of document.querySelectorAll("[data-chatgpt-help]")) {
    link.href = account.help_page;
  }
  const plan = currentProvider()?.id === "chatgpt";
  $("chatgpt-in-use").hidden = !(plan && account.plan_allowed);
  const who = account.email || "your ChatGPT account";
  $("chatgpt-account").textContent = account.signed_in
    ? (account.plan_allowed ? `Signed in as ${who}.`
      : `Signed in as ${who}, but Jobcu isn't allowed to use your plan yet.`)
    : account.accounts.length ? "Signed out. Choose Continue with ChatGPT to sign in again."
      : "Not signed in yet.";
  $("chatgpt-continue").hidden = account.signed_in;
  $("chatgpt-another").hidden = !account.accounts.length;  // "another" once there is one
  $("chatgpt-allow").hidden = !(account.signed_in && !account.plan_allowed);
  $("chatgpt-sign-out").hidden = !account.signed_in;
  const several = account.accounts.length > 1 && !account.signed_in;
  $("chatgpt-accounts-field").hidden = !several;
  $("chatgpt-accounts").replaceChildren(...account.accounts.map((item) =>
    el("option", { value: item.id, text: item.email || "ChatGPT account",
      selected: item.id === account.active })));
  if (plan && account.welcome && !$("chatgpt-welcome").open) $("chatgpt-welcome").showModal();
}

/** Opens OpenAI's sign-in page; OpenAI brings the browser back to Jobcu's settings. */
async function signInWithChatGPT(button, choice) {
  await busy(button, async () => {
    setStatus($("chatgpt-status"), "", "Opening ChatGPT sign-in…");
    try {
      const result = await api("/api/chatgpt/sign-in", { method: "POST", body: choice });
      // Remember the choice on screen until the person saves it: only Save changes settings.
      try { sessionStorage.setItem("jobcu-provider", state.provider); } catch { /* private */ }
      window.location.href = result.url;
    } catch (error) {
      setStatus($("chatgpt-status"), "problem", error.message);
    }
  });
}

/** Back from OpenAI's sign-in page: say how it went, once, and load the plan's models. */
function showChatGPTReturn() {
  if (!new URLSearchParams(window.location.search).has("chatgpt")) return;
  history.replaceState(null, "", "/#/settings");
  let chosen = null;
  try { chosen = sessionStorage.getItem("jobcu-provider"); } catch { /* private window */ }
  if (chosen && state.settings.providers.some((p) => p.id === chosen)) {
    state.provider = chosen;
    renderProviderOptions();
    renderProviderDetails();
  }
  const result = state.settings.chatgpt.last_result;
  if (result) {
    const needsPick = result.ok && (
      state.settings.ai.provider !== "chatgpt" || !state.settings.ai.model.trim()
    );
    const next = needsPick ? " Pick a model below and press Save." : "";
    setStatus($("chatgpt-status"), result.ok ? "ok" : "problem", result.message + next);
    if (result.ok && state.provider === "chatgpt" && state.settings.chatgpt.plan_allowed) {
      loadModels($("load-models"));
    }
  }
}

/** The Claude plan: the person's own Claude Code on this computer, signed in with their plan.
    Jobcu keeps no Claude sign-in: installing and signing in happen in Claude Code itself. */
function renderClaude() {
  const status = state.settings.claude;
  for (const [attribute, page] of [["data-claude-usage", status.usage_page],
    ["data-claude-help", status.help_page], ["data-claude-install", status.install_page]]) {
    for (const link of document.querySelectorAll(`[${attribute}]`)) link.href = page;
  }
  $("claude-sign-in-command").textContent = status.sign_in_command;
  const shown = currentProvider()?.id === "claude";
  $("claude-in-use").hidden = !(shown && status.ready);
  const who = status.email ? `signed in as ${status.email}` : "signed in with your Claude account";
  let line = !status.checked ? "Checking Claude Code on this computer…"
    : status.ready ? `Claude Code ${status.version} is ready, ${who}`
      + `${status.plan ? ` (${status.plan})` : ""}.` : status.problem;
  if (status.paused) line += ` ${status.paused}`;
  $("claude-account").textContent = line;
  $("claude-steps").hidden = !status.checked || status.ready;
  const meters = (status.usage || []).map((meter) => `${meter.label} ${meter.percent}% used`
    + (meter.resets_at ? ` (resets ${new Date(meter.resets_at).toLocaleString([],
      { weekday: "short", hour: "2-digit", minute: "2-digit" })})` : ""));
  $("claude-usage").hidden = !(status.ready && meters.length);
  $("claude-usage").textContent = `Your plan now: ${meters.join(" · ")}.`;
  $("claude-extra-usage").hidden = !(status.ready && status.extra_usage);
}

/** Checks Claude Code again (`fresh`), or reads the last check when it is recent. */
async function checkClaude(fresh, button) {
  const check = async () => {
    try {
      state.settings.claude = await api(fresh ? "/api/claude/check" : "/api/claude",
        fresh ? { method: "POST" } : {});
      setStatus($("claude-status"), "", "");
    } catch (error) {
      setStatus($("claude-status"), "problem", error.message);
    }
    renderClaude();
    renderChecklist();
  };
  if (button) await busy(button, check);
  else await check();
}

/** The Gemini plan: the person's own Antigravity CLI (`agy`) on this computer, signed in with
    their personal Google account. Jobcu keeps no Google sign-in. */
function renderGeminiPlan() {
  const status = state.settings.gemini_plan;
  for (const [attribute, page] of [["data-gemini-plan-usage", status.usage_page],
    ["data-gemini-plan-help", status.help_page],
    ["data-gemini-plan-install", status.install_page]]) {
    for (const link of document.querySelectorAll(`[${attribute}]`)) link.href = page;
  }
  $("gemini-plan-sign-in-command").textContent = status.sign_in_command;
  const shown = currentProvider()?.id === "gemini_plan";
  $("gemini-plan-in-use").hidden = !(shown && status.ready);
  const who = status.email ? `signed in as ${status.email}` : "signed in with your Google account";
  let line = !status.checked ? "Checking Antigravity CLI on this computer…"
    : status.ready ? `Antigravity CLI ${status.version} is ready, ${who}.` : status.problem;
  if (status.paused) line += ` ${status.paused}`;
  $("gemini-plan-account").textContent = line;
  $("gemini-plan-steps").hidden = !status.checked || status.ready;
  const meters = (status.usage || []).map((meter) => `${meter.label} ${meter.percent}% used`
    + (meter.resets_at ? ` (resets ${new Date(meter.resets_at).toLocaleString([],
      { weekday: "short", hour: "2-digit", minute: "2-digit" })})` : ""));
  $("gemini-plan-usage").hidden = !(status.ready && meters.length);
  $("gemini-plan-usage").textContent = `Your plan now: ${meters.join(" · ")}.`;
  $("gemini-plan-extra-usage").hidden = !(status.ready && status.extra_usage);
}

/** Checks Antigravity CLI again (`fresh`), or reads the last check when it is recent. */
async function checkGeminiPlan(fresh, button) {
  const check = async () => {
    try {
      state.settings.gemini_plan = await api(fresh ? "/api/gemini-plan/check" : "/api/gemini-plan",
        fresh ? { method: "POST" } : {});
      setStatus($("gemini-plan-status"), "", "");
    } catch (error) {
      setStatus($("gemini-plan-status"), "problem", error.message);
    }
    renderGeminiPlan();
    renderChecklist();
  };
  if (button) await busy(button, check);
  else await check();
}

function renderCustomReasoning() {
  $("chat-reasoning-fields").hidden = $("compatible-protocol").value !== "chat_completions";
  $("compatible-medium-field").hidden = $("compatible-reasoning").value !== "effort";
}

function renderResearchOptions() {
  $("research-provider").replaceChildren(
    el("option", { value: "", text: "Same as main AI" }),
    ...state.settings.providers.filter((p) => p.can_research && !p.plan).map((provider) =>
      el("option", { value: provider.id, text: provider.name })),
  );
  $("research-provider").value = state.settings.ai.research_provider || "";
  $("research-model").value = state.settings.ai.research_model || "";
  renderResearchDetails();
}

function renderResearchDetails() {
  const id = $("research-provider").value;
  const provider = state.settings.providers.find((p) => p.id === id);
  $("research-provider-details").hidden = !provider;
  if (provider) renderKeyRow($("research-key-row"), provider.key, "Research provider API key");
  setStatus($("research-ai-status"), "", "");
  renderAiWebHint();
}

function renderAiWebHint() {
  const research = state.settings.providers.find((p) => p.id === $("research-provider").value);
  $("request-recovery-field").hidden = !(currentProvider()?.can_recover_requests
    || research?.can_recover_requests);
  $("flex-field").hidden = !(currentProvider()?.can_flex || research?.can_flex);
  const mainCannotResearch = currentProvider() && !currentProvider().can_research;
  const main = $("model").value.trim();
  const documentModel = $("reasoning-model").value.trim();
  const separateDocument = documentModel && documentModel !== main;
  const tasks = separateDocument
    ? `Documents and interpretation use ${documentModel}; job matching uses your main model.`
    : "Your main model reads your documents and matches jobs.";
  $("ai-setup-summary").textContent = tasks + (research
    ? ` Online research uses ${research.name} / ${$("research-model").value.trim() || "choose a model"}.`
    : mainCannotResearch
      ? " Add an online research provider in advanced settings for web checks."
      : separateDocument
        ? ` Online research also uses ${documentModel}, where supported.`
        : " It also handles online research where supported. No second AI is needed.");
  const notices = [...new Set([currentProvider()?.reasoning_notice, research?.reasoning_notice]
    .filter(Boolean))];
  if (notices.length) $("ai-setup-summary").textContent += " " + notices.join(" ");
  $("ai-web-hint").hidden = false;
  if (research) {
    $("ai-web-hint").textContent = `Online research uses your separate ${research.name} model. `
      + "Access depends on that model and account allowance; unchecked conditions stay labelled.";
  } else {
    $("ai-web-hint").textContent = mainCannotResearch
      ? "Jobcu has no online research through this provider. Choose a separate online research "
        + "provider to keep those checks. Otherwise conditions needing research stay ‘not checked’."
      : "Online checks use your chosen model and provider allowance. If unavailable, Jobcu "
        + "explains once and conditions needing research stay ‘not checked’.";
  }
}

/** Shows "Saved (ends in ••••abcd)" with Replace/Remove, or an input with Save. */
function renderKeyRow(row, status, label, editing = false) {
  const update = (newStatus) => {
    Object.assign(status, newStatus);
    renderKeyRow(row, status, label);
    // The main and research choices can share a saved key. Keep both visible rows truthful.
    if (row !== $("ai-key-row") && currentProvider()?.key === status) {
      renderKeyRow($("ai-key-row"), status, $("ai-key-label").textContent);
    }
    const research = state.settings.providers.find((p) => p.id === $("research-provider").value);
    if (row !== $("research-key-row") && research?.key === status) renderResearchDetails();
    renderChecklist();
  };

  if (status.saved && !editing) {
    row.replaceChildren(
      el("span", { class: "key-saved", text: `Saved (ends in ${status.hint})` }),
      el("button", {
        type: "button",
        class: "secondary",
        text: "Replace",
        onclick: () => renderKeyRow(row, status, label, true),
      }),
      el("button", {
        type: "button",
        class: "link",
        text: "Remove",
        onclick: async (event) => {
          if (!confirm(`Remove the saved ${label}?`)) return;
          await busy(event.target, async () =>
            update(await api(`/api/keys/${status.name}`, { method: "DELETE" })),
          );
        },
      }),
    );
    return;
  }

  const input = el("input", {
    type: "password",
    autocomplete: "off",
    spellcheck: "false",
    "aria-label": label,
    placeholder: "Paste here",
  });
  const message = el("small", { class: "muted" });
  const save = el("button", { type: "submit", text: "Save" });
  // A form, so pressing Enter in the box saves too.
  const form = el(
    "form",
    {
      class: "key-row",
      onsubmit: async (event) => {
        event.preventDefault();
        if (!input.value.trim()) {
          message.textContent = "Please paste the key first.";
          return;
        }
        await busy(save, async () => {
          try {
            const body = { value: input.value };
            update(await api(`/api/keys/${status.name}`, { method: "PUT", body }));
          } catch (error) {
            message.textContent = error.message;
          }
        });
      },
    },
    input,
    save,
  );
  if (status.saved) {
    form.append(
      el("button", {
        type: "button",
        class: "link",
        text: "Cancel",
        onclick: () => renderKeyRow(row, status, label),
      }),
    );
  }
  row.replaceChildren(form, message);
}

async function loadModels(button) {
  await busy(button, async () => {
    const status = $("model-list-status");
    status.textContent = "Asking the provider for its models…";
    try {
      const result = await api("/api/ai/models", {
        method: "POST",
        body: { provider: state.provider, base_url: $("base-url").value,
          compatible_protocol: $("compatible-protocol").value },
      });
      if (result.error) {
        status.textContent = result.error;
        return;
      }
      $("model-list").replaceChildren(...result.models.map((name) =>
        el("option", { value: name, label: result.labels?.[name] })));
      status.textContent = result.models.length
        ? `${result.models.length} models found. Click the Model box to pick one.`
        : "The provider didn't list any models. You can type a model name instead.";
    } catch (error) {
      status.textContent = error.message;
    }
  });
}

async function saveAiChoice() {
  const body = {
    provider: state.provider,
    model: $("model").value,
    reasoning_model: $("reasoning-model").value,
    base_url: $("base-url").value,
    compatible_protocol: $("compatible-protocol").value,
    compatible_reasoning: $("compatible-reasoning").value,
    compatible_medium: $("compatible-medium").value,
    research_provider: currentProvider()?.plan ? null : $("research-provider").value || null,
    research_model: currentProvider()?.plan ? "" : $("research-model").value,
    recover_interrupted_requests: $("request-recovery").checked,
    flex_processing: $("flex-processing").checked,
    scoring_effort: $("scoring-effort").value || null,
    reasoning_effort: $("reasoning-effort").value || null,
  };
  // Only the AI part is replaced, so the key rows keep their live status objects.
  state.settings.ai = (await api("/api/settings/ai", { method: "PUT", body })).ai;
  renderAiWebHint();
  await loadUsage();
  renderChecklist();
}

// ---------------------------------------------------------------------------
// Score check
// ---------------------------------------------------------------------------

const SCORED_CHOICES = [
  ["good", "Good fit"],
  ["okay", "Okay"],
  ["poor", "Poor"],
];
const TITLE_CHOICES = [
  ["unrelated", "Right, not for me"],
  ["worth_a_look", "No, worth a look"],
];

async function loadQuality() {
  state.quality = await api("/api/quality");
  renderQuality();
}

function renderQuality() {
  const { ads, progress, blockers } = state.quality;
  $("quality-progress").textContent =
    `Jobs: ${progress.scored.rated} of ${progress.scored.collected} answered ` +
    `(Jobcu keeps up to ${progress.scored.wanted}). ` +
    `Titles: ${progress.title_only.rated} of ${progress.title_only.collected} answered.`;
  fillQuality($("quality-scored"), ads.filter((ad) => ad.kind === "scored"), blockers,
              "Run a search first: Jobcu keeps a few of its jobs here.");
  fillQuality($("quality-titles"), ads.filter((ad) => ad.kind === "title_only"), blockers,
              "Nothing left out yet.");
}

function fillQuality(container, ads, blockers, emptyText) {
  if (!ads.length) {
    container.replaceChildren(el("p", { class: "muted", text: emptyText }));
    return;
  }
  container.replaceChildren(...ads.map((ad) => qualityRow(ad, blockers)));
}

function qualityRow(ad, blockers) {
  const choices = ad.kind === "scored" ? SCORED_CHOICES : TITLE_CHOICES;
  const where = [ad.company, ad.location].filter(Boolean).join(" · ");
  const head = el(
    "div",
    { class: "quality-head" },
    el("strong", { text: ad.title }),
    el("span", { class: "muted", text: where }),
  );
  const parts = [head];
  if (ad.kind === "scored" && ad.description_is_complete === false) {
    parts.push(el("p", { class: "check-estimate", text:
      "Only a short summary was saved. Open the original ad before rating; requirements may be missing." }));
  }
  if (ad.url) {
    parts.push(el("p", {}, el("a", { href: safeUrl(ad.url), target: "_blank",
                                     rel: "noopener noreferrer", text: "Open the ad" })));
  }
  if (ad.text) {
    parts.push(el("details", {},
      el("summary", { text: "Read the ad" }),
      el("pre", { class: "quality-text", text: ad.text })));
  }
  const buttons = choices.map(([value, label]) =>
    el("button", {
      type: "button",
      class: ad.rating === value ? "" : "secondary",
      text: label,
      onclick: () => rateAd(ad, { rating: ad.rating === value ? null : value }),
    }),
  );
  parts.push(el("div", { class: "actions" }, ...buttons,
    ad.rating && ad.score !== null
      ? el("span", { class: "muted", text: `Jobcu gave ${ad.score}` })
      : el("span", {}),
  ));
  if (ad.kind === "scored" && ad.rating && ad.rating !== "good") {
    parts.push(el("div", { class: "checks" }, ...blockers.map((blocker) => {
      const box = el("input", {
        type: "checkbox",
        ...(ad.blockers.includes(blocker.id) ? { checked: "" } : {}),
        onchange: (event) => {
          const chosen = event.target.checked
            ? [...ad.blockers, blocker.id]
            : ad.blockers.filter((id) => id !== blocker.id);
          rateAd(ad, { blockers: chosen });
        },
      });
      return el("label", { class: "check" }, box, el("span", { text: blocker.label }));
    })));
  }
  return el("div", { class: "quality-row" }, ...parts);
}

async function rateAd(ad, changes) {
  const body = {
    rating: changes.rating !== undefined ? changes.rating : ad.rating,
    blockers: changes.blockers !== undefined ? changes.blockers : ad.blockers,
    note: ad.note || "",
  };
  const result = await api(`/api/quality/${ad.id}`, { method: "PUT", body });
  Object.assign(ad, result.ad);
  state.quality.progress = result.progress;
  renderQuality();
}

// ---------------------------------------------------------------------------
// Usage, limits, prices and job sources
// ---------------------------------------------------------------------------

const PROVIDER_NAMES = {
  anthropic: "Anthropic",
  chatgpt: "ChatGPT plan",
  claude: "Claude plan",
  gemini: "Google",
  gemini_plan: "Gemini plan",
  openai: "OpenAI",
  openrouter: "OpenRouter",
  mimo: "Xiaomi",
  openai_compatible: "Other",
};

function money(part) {
  if (part.unreported_requests) {
    const known = part.cost ? `estimated ${part.cost.toFixed(2)} ${part.currency || ""}`.trim() : "cost unknown";
    return `${known} (${part.unreported_requests} request(s) missing complete usage)`;
  }
  if (!part.cost && !part.cost_is_complete) return "cost unknown (prices or usage incomplete)";
  const amount = `${part.cost.toFixed(2)} ${part.currency || ""}`.trim();
  return part.cost_is_complete ? `about ${amount}` : `estimated ${amount} (incomplete)`;
}

/** What a search like the recent ones with this AI used, shown before starting one. */
function renderCostPreview(usage) {
  const typical = usage.typical_search;
  const preview = $("search-cost-preview");
  preview.hidden = !typical;
  if (!typical) return;
  const last = typical.searches === 1 ? "your last search" : `your last ${typical.searches} searches`;
  if (isPlan(state.settings?.ai.provider)) {
    preview.textContent = `A search like ${last} with this AI uses about ${tokens(typical.tokens)}`
      + ` of your ${PROVIDER_NAMES[state.settings.ai.provider]}, at no API cost.`;
    return;
  }
  const amount = `${typical.token_cost.toFixed(2)} ${typical.currency || ""}`.trim();
  let text = `A search like ${last} with this AI uses about ${tokens(typical.tokens)} `
    + `(${typical.cost_is_complete ? "about" : "at least"} ${amount})`;
  if (typical.web_searches) {
    text += ` and about ${typical.web_searches.toLocaleString()} web searches`;
    const free = usage.free_web_searches;
    if (free) {
      const left = Math.max(0, free.allowance - free.used);
      text += `; ${left.toLocaleString()} of your ${free.allowance.toLocaleString()} free web `
        + "searches are left this month";
    }
  }
  preview.textContent = `${text}.`;
}

function isPlan(providerId) {
  return Boolean(state.settings?.providers.find((p) => p.id === providerId)?.plan);
}

function tokens(count) {
  return `${count.toLocaleString()} tokens`;
}

async function loadUsage() {
  state.usage = await api("/api/usage");
  renderUsage();
}

function renderUsage() {
  const usage = state.usage;
  renderChecklist();
  const ordinary = usage.ordinary_this_month || usage.this_month;
  $("usage-month").textContent = `Ordinary monthly AI use: ${tokens(ordinary.tokens)}, ${money(ordinary)}`;
  $("usage-extra").replaceChildren(...(usage.extra_allowances || []).map((item) => el("p", {
    text: `${item.label}: estimated ${item.spent.toFixed(2)} of ${item.ceiling.toFixed(2)} ${item.currency}`
      + (item.cost_is_complete ? "" : " (incomplete usage; additional charges may be missing)")
      + ". Separate from your ordinary monthly limit; previous spending is retained.",
  })));
  $("usage-models").replaceChildren(
    ...usage.this_month.by_model.map((row) =>
      el(
        "li",
        {},
        el("span", { text: `${PROVIDER_NAMES[row.provider] || row.provider} · ${row.model}` }),
        el("span", { class: "used", text: `${tokens(row.tokens)}, ${isPlan(row.provider)
          ? "included in your plan" : money(row)}` }),
      ),
    ),
  );
  const plans = new Set([state.settings?.ai.provider,
    ...usage.this_month.by_model.map((row) => row.provider)].filter(isPlan));
  $("usage-plan").hidden = !plans.size;
  $("usage-plan-chatgpt").hidden = !plans.has("chatgpt");
  $("usage-plan-claude").hidden = !plans.has("claude");
  $("usage-plan-gemini").hidden = !plans.has("gemini_plan");
  $("usage-last").textContent = usage.last_search
    ? `Last search: ${tokens(usage.last_search.tokens)}, ${money(usage.last_search)}.`
    : "No search yet.";
  renderCostPreview(usage);

  $("travel-usage").textContent =
    `This month: ${usage.travel.routes_this_month.toLocaleString()} of ` +
    `${usage.limits.maps_monthly_routes.toLocaleString()} travel-time look-ups.`;
  $("scoring-cap").value = usage.limits.scoring_cap ?? "";
  $("web-search-cap").value = usage.limits.web_search_cap ?? "";
  $("free-web-searches").value = usage.limits.free_web_searches ?? "";
  $("searches-per-month").value = usage.limits.searches_per_month ?? "";
  $("maps-memory-days").value = usage.limits.maps_memory_days || "";
  $("paid-limits-stop").checked = usage.limits.paid_limits !== "tell";
  const free = usage.free_web_searches;
  $("free-searches-used").textContent = free
    ? `This month: ${free.used.toLocaleString()} of ${free.allowance.toLocaleString()} used ` +
      `at ${PROVIDER_NAMES[free.provider] || free.provider}, ` +
      `${Math.max(0, free.allowance - free.used).toLocaleString()} left.`
    : "";
  $("token-limit").value = usage.limits.monthly_token_limit ?? "";
  $("cost-limit").value = usage.limits.monthly_cost_limit ?? "";
  renderPrices(usage.prices);
  renderSources(usage.sources);
}

function priceRow(price = {}) {
  const field = (label, input, className = "") => el("label",
    { class: `price-field ${className}` }, el("span", { text: label }), input);
  const provider = el("select", { class: "price-provider" },
    ...Object.entries(PROVIDER_NAMES).filter(([id]) => !isPlan(id) || price.provider === id)
      .map(([id, name]) =>
      el("option", { value: id, text: name, ...(price.provider === id ? { selected: "" } : {}) }),
    ),
  );
  return el(
    "div",
    { class: "price-row" },
    field("Provider", provider, "price-provider-field"),
    field("Model name", el("input", { class: "price-model", type: "text", placeholder: "Model name",
                  value: price.model || "", spellcheck: "false" }), "price-model-field"),
    field("Input / million", el("input", { class: "price-in", type: "number", min: "0", step: "0.01",
                  placeholder: "In, per million", value: price.input_per_million ?? "" })),
    field("Output / million", el("input", { class: "price-out", type: "number", min: "0", step: "0.01",
                  placeholder: "Out, per million", value: price.output_per_million ?? "" })),
    field("Cached input / million", el("input", { class: "price-cache", type: "number", min: "0", step: "0.001",
                  "aria-label": "Cached input price per million tokens",
                  placeholder: "Cached in, per million", value: price.cached_input_per_million ?? "" })),
    field("Search / thousand", el("input", { class: "price-web", type: "number", min: "0", step: "0.01",
                  "aria-label": "Web search price per thousand uses",
                  placeholder: "Search, per thousand", value: price.web_search_per_thousand ?? "" })),
    field("Currency", el("input", { class: "price-currency", type: "text", placeholder: "USD",
                  value: price.currency || "USD", size: "5" })),
    el("button", { type: "button", class: "secondary", text: "Remove",
                   onclick: (event) => event.target.closest(".price-row").remove() }),
  );
}

function renderPrices(prices) {
  $("price-rows").replaceChildren(...prices.map(priceRow));
}

function readPrices() {
  return [...document.querySelectorAll(".price-row")]
    .map((row) => ({
      provider: row.querySelector(".price-provider").value,
      model: row.querySelector(".price-model").value.trim(),
      input_per_million: Number(row.querySelector(".price-in").value || 0),
      output_per_million: Number(row.querySelector(".price-out").value || 0),
      cached_input_per_million: row.querySelector(".price-cache").value === ""
        ? null : Number(row.querySelector(".price-cache").value),
      web_search_per_thousand: row.querySelector(".price-web").value === ""
        ? null : Number(row.querySelector(".price-web").value),
      currency: row.querySelector(".price-currency").value.trim().toUpperCase() || "USD",
    }))
    .filter((price) => price.model);
}

function renderSources(sources) {
  $("source-list").replaceChildren(
    ...sources.map((source) => {
      const box = el("input", {
        type: "checkbox",
        ...(source.enabled ? { checked: "" } : {}),
        onchange: () => saveSources(),
      });
      box.dataset.sourceId = source.id;
      const used = source.requests_this_month
        ? `${source.requests_today} ${source.unit || "requests"} today, ${source.requests_this_month} this month`
        : source.needs_key
          ? "needs a key in Settings"
          : "";
      return el(
        "li",
        {},
        el("label", { class: "check" }, box, el("span", { text: source.name })),
        el("span", { class: "used", text: used }),
        ...(source.note ? [el("p", { class: "field-hint source-note", text: source.note })] : []),
      );
    }),
  );
}

async function saveSources() {
  const disabled = [...document.querySelectorAll("#source-list input[type=checkbox]")]
    .filter((box) => !box.checked)
    .map((box) => box.dataset.sourceId);
  const enabled = [...document.querySelectorAll("#source-list input[type=checkbox]")]
    .filter((box) => box.checked)
    .map((box) => box.dataset.sourceId);
  try {
    state.usage = await api("/api/settings/sources", { method: "PUT", body: { disabled, enabled } });
    setStatus($("sources-status"), "ok", "Saved.");
  } catch (error) {
    setStatus($("sources-status"), "problem", error.message);
  }
}

function setUpUsageActions() {
  $("save-limits").addEventListener("click", (event) =>
    busy(event.target, async () => {
      const value = (id) => ($(id).value.trim() === "" ? null : Number($(id).value));
      try {
        state.usage = await api("/api/settings/limits", {
          method: "PUT",
          body: {
            scoring_cap: value("scoring-cap"),
            web_search_cap: value("web-search-cap"),
            free_web_searches: value("free-web-searches"),
            searches_per_month: value("searches-per-month"),
            maps_memory_days: value("maps-memory-days"),
            paid_limits: $("paid-limits-stop").checked ? "stop" : "tell",
            monthly_token_limit: value("token-limit"),
            monthly_cost_limit: value("cost-limit"),
          },
        });
        renderUsage();
        setStatus($("limits-status"), "ok", "Saved.");
      } catch (error) {
        setStatus($("limits-status"), "problem", error.message);
      }
    }),
  );

  $("add-price").addEventListener("click", () => $("price-rows").append(priceRow()));

  $("save-prices").addEventListener("click", (event) =>
    busy(event.target, async () => {
      try {
        state.usage = await api("/api/settings/prices", {
          method: "PUT",
          body: { prices: readPrices() },
        });
        renderUsage();
        setStatus($("prices-status"), "ok", "Saved.");
      } catch (error) {
        setStatus($("prices-status"), "problem", error.message);
      }
    }),
  );
}

function setUpSettingsActions() {
  setUpUsageActions();
  for (const id of ["model", "reasoning-model", "research-model"]) {
    $(id).addEventListener("input", renderAiWebHint);
  }
  $("compatible-protocol").addEventListener("change", renderCustomReasoning);
  $("compatible-reasoning").addEventListener("change", renderCustomReasoning);
  $("research-provider").addEventListener("change", () => {
    const same = $("research-provider").value === state.settings.ai.research_provider;
    $("research-model").value = same ? state.settings.ai.research_model : "";
    renderResearchDetails();
  });
  $("chatgpt-continue").addEventListener("click", (event) => signInWithChatGPT(event.target, {
    account: $("chatgpt-accounts-field").hidden ? null : $("chatgpt-accounts").value || null,
  }));
  $("chatgpt-allow").addEventListener("click", (event) =>
    signInWithChatGPT(event.target, { allow_plan: true }));
  $("chatgpt-another").addEventListener("click", (event) =>
    signInWithChatGPT(event.target, { another: true }));
  $("chatgpt-sign-out").addEventListener("click", (event) =>
    busy(event.target, async () => {
      try {
        const result = await api("/api/chatgpt/sign-out", { method: "POST" });
        state.settings.chatgpt = result;
        renderChatGPT();
        renderChecklist();
        setStatus($("chatgpt-status"), "ok", result.message);
      } catch (error) {
        setStatus($("chatgpt-status"), "problem", error.message);
      }
    }),
  );
  $("claude-check").addEventListener("click", (event) => checkClaude(true, event.target));
  $("gemini-plan-check").addEventListener("click",
    (event) => checkGeminiPlan(true, event.target));
  $("chatgpt-welcome-ok").addEventListener("click", async () => {
    $("chatgpt-welcome").close();
    try {
      state.settings.chatgpt = await api("/api/chatgpt/welcome-seen", { method: "POST" });
    } catch {
      // Shown again next time; nothing else depends on it.
    }
  });
  $("check-research-ai").addEventListener("click", (event) =>
    busy(event.target, async () => {
      setStatus($("research-ai-status"), "", "Testing the research model connection…");
      try {
        await saveAiChoice();
        const result = await api("/api/ai/research-check", { method: "POST" });
        setStatus($("research-ai-status"), result.ok ? "ok" : "problem", result.message);
      } catch (error) {
        setStatus($("research-ai-status"), "problem", error.message);
      }
    }),
  );
  $("use-recommended").addEventListener("click", (event) =>
    busy(event.target, async () => {
      try {
        await api("/api/settings/recommended", { method: "POST" });
        await loadSettings();
        await loadUsage();
        const key = currentProvider()?.key;
        setStatus($("recommended-status"), "ok", key?.saved
          ? "Done. Test the connection below to check your Google key."
          : "Done. Now save your Google AI Studio key below and test the connection.");
      } catch (error) {
        setStatus($("recommended-status"), "problem", error.message);
      }
    }),
  );

  $("save-ai").addEventListener("click", (event) =>
    busy(event.target, async () => {
      try {
        await saveAiChoice();
        setStatus($("ai-status"), "ok", "Saved.");
      } catch (error) {
        setStatus($("ai-status"), "problem", error.message);
      }
    }),
  );

  $("check-ai").addEventListener("click", (event) =>
    busy(event.target, async () => {
      setStatus($("ai-status"), "", "Testing the connection. This can take up to a minute…");
      try {
        await saveAiChoice();
        const result = await api("/api/ai/check", { method: "POST" });
        setStatus($("ai-status"), result.ok ? "ok" : "problem", result.message);
      } catch (error) {
        setStatus($("ai-status"), "problem", error.message);
      }
    }),
  );

  $("load-models").addEventListener("click", (event) => loadModels(event.target));

  $("check-travel").addEventListener("click", (event) =>
    busy(event.target, async () => {
      setStatus($("travel-status"), "", "Testing…");
      try {
        const result = await api("/api/travel/check", { method: "POST" });
        setStatus($("travel-status"), result.ok ? "ok" : "problem", result.message);
      } catch (error) {
        setStatus($("travel-status"), "problem", error.message);
      }
    }),
  );

  for (const button of document.querySelectorAll("[data-check-site]")) {
    const site = button.dataset.checkSite;
    button.addEventListener("click", () =>
      busy(button, async () => {
        setStatus($(`${site}-status`), "", "Testing…");
        try {
          const result = await api(`/api/job-sites/${site}/check`, { method: "POST" });
          setStatus($(`${site}-status`), result.ok ? "ok" : "problem", result.message);
        } catch (error) {
          setStatus($(`${site}-status`), "problem", error.message);
        }
      }),
    );
  }
}

// ---------------------------------------------------------------------------
// Start
// ---------------------------------------------------------------------------

const RESET_SCOPES = {
  search: {
    title: "Clear search data?",
    description: "Delete search text, history, results, saved/applied/hidden jobs, " +
      "excluded links and search caches. This also forgets previously read information. " +
      "Your next search may repeat paid AI work.",
    preserved: "Your documents, optional review sample, saved settings, keys and usage counters stay.",
  },
  review: {
    title: "Clear review sample?",
    description: "Delete the sampled ads and all ratings and notes in this review tool. Future searches can collect a new sample.",
    preserved: "Your search results, documents, saved jobs, settings, keys and usage counters stay.",
  },
  all: {
    title: "Reset Jobcu data?",
    description: "Delete all other files in Jobcu's data folder, including uploaded documents, search text/history/results, marked jobs, excluded links, review records, caches and logs.",
    preserved: "Saved settings, keys, assistant permissions and usage counters stay. Original files and backups outside this folder stay. This does not securely erase OS snapshots or backups.",
  },
};

function setUpResetActions() {
  // This is a transient signal, never a copy of private data in browser storage.
  const channel = typeof BroadcastChannel === "function" ? new BroadcastChannel("jobcu-reset") : null;
  if (channel) channel.onmessage = () => location.reload();
  let scope = null;
  let resetting = false;
  const dialog = $("reset-dialog");
  for (const button of document.querySelectorAll("[data-reset]")) {
    button.addEventListener("click", () => {
      scope = button.dataset.reset;
      const details = RESET_SCOPES[scope];
      $("reset-title").textContent = details.title;
      $("reset-description").textContent = details.description;
      $("reset-preserved").textContent = details.preserved;
      $("reset-confirmed").checked = false;
      $("confirm-reset").disabled = true;
      setStatus($("reset-status"), "", "");
      dialog.showModal();
    });
  }
  $("reset-confirmed").addEventListener("change", () => {
    $("confirm-reset").disabled = !$("reset-confirmed").checked || resetting;
  });
  $("cancel-reset").addEventListener("click", () => dialog.close());
  dialog.addEventListener("cancel", (event) => { if (resetting) event.preventDefault(); });
  $("confirm-reset").addEventListener("click", async () => {
    if (!scope || !$("reset-confirmed").checked || resetting) return;
    resetting = true;
    $("confirm-reset").disabled = true;
    $("cancel-reset").disabled = true;
    $("reset-confirmed").disabled = true;
    setStatus($("reset-status"), "", "Clearing data…");
    try {
      await api("/api/data/reset", { method: "POST", body: { scope, confirm: "RESET" } });
      clearTimeout(pollTimer);
      if (channel) channel.postMessage("reset");
      location.reload();
    } catch (error) {
      setStatus($("reset-status"), "problem", error.message);
    } finally {
      resetting = false;
      $("cancel-reset").disabled = false;
      $("reset-confirmed").disabled = false;
      $("confirm-reset").disabled = !$("reset-confirmed").checked;
    }
  });
}

function setUpHelpCopy() {
  const button = $("save-help-copy");
  const status = $("help-copy-status");
  button.addEventListener("click", () => busy(button, async () => {
    setStatus(status, "", "Preparing the file. This can take a minute…");
    let response;
    try {
      response = await fetch("/api/help-copy", {
        method: "POST",
        headers: { "X-Jobcu": "1", "Content-Type": "application/json" },
        body: JSON.stringify({ note: $("help-copy-note").value }),
      });
    } catch {
      $("engine-problem").hidden = false;
      setStatus(status, "problem", "Jobcu's engine isn't answering.");
      return;
    }
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      const message = typeof data.detail === "string" ? data.detail : "";
      setStatus(status, "problem", message || "The copy couldn't be made. Please try again.");
      return;
    }
    const disposition = response.headers.get("Content-Disposition") || "";
    const name = /filename="([^"]+)"/.exec(disposition)?.[1] || "Jobcu-copy-for-help.zip";
    const link = el("a", { href: URL.createObjectURL(await response.blob()), download: name, hidden: true });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 60_000);
    setStatus(status, "ok", `Saved as "${name}", usually in your Downloads folder. Send that file to the person helping you.`);
  }));
}

/** The page's own errors go to Jobcu's log, so a copy for help shows them too. */
function reportBrowserProblems() {
  let left = 5;
  const send = (message, where) => {
    if (left-- <= 0) return;
    fetch("/api/browser-problem", {
      method: "POST",
      headers: { "X-Jobcu": "1", "Content-Type": "application/json" },
      body: JSON.stringify({ message: String(message).slice(0, 1000), where: String(where).slice(0, 300) }),
    }).catch(() => {});
  };
  window.addEventListener("error", (event) => send(event.message, `${event.filename}:${event.lineno}`));
  window.addEventListener("unhandledrejection", (event) =>
    send(event.reason?.stack || event.reason, "a promise nobody waited for"));
}

async function start() {
  reportBrowserProblems();
  window.addEventListener("hashchange", showView);
  setUpSettingsActions();
  setUpDocumentActions();
  setUpConditionActions();
  setUpSearchActions();
  setUpResetActions();
  setUpHelpCopy();
  showView();
  try {
    const about = await api("/api/about");
    $("about-version").textContent = `Jobcu ${about.version}`;
    $("about-copyright").textContent = about.copyright;
    $("footer-copyright").textContent = about.copyright;
    $("about-data-folder").textContent = about.data_folder;
    await Promise.all([loadSettings(), loadDocuments(), loadSearchForm(), loadUsage()]);
    showChatGPTReturn();
  } catch {
    // The engine problem message is already visible.
  }
}

start();
