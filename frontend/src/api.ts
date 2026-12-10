import type {
  CreationData,
  AdventureList,
  AdventureStatus,
  NextOffers,
  Campaign,
  CampaignSummary,
  GuidebookOptions,
  Layout,
  LibraryStatus,
  Character,
  ContextReport,
  GenerateEvent,
  LevelUpInfo,
  Message,
  Settings,
  SheetActionBody,
  SheetActionResult,
  Status,
  Template,
  TurnEvent,
} from "./types";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`/api${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      detail = (await resp.json()).detail ?? detail;
    } catch {
      /* not JSON */
    }
    throw new Error(detail);
  }
  return resp.status === 204 ? (undefined as T) : resp.json();
}

export const api = {
  status: () => request<Status>("/status"),
  saveSettings: (s: Partial<Settings>) =>
    request<Settings>("/settings", { method: "PUT", body: JSON.stringify(s) }),
  library: () => request<LibraryStatus>("/library"),
  setLibraryPath: (path: string) =>
    request<LibraryStatus>("/library", { method: "PUT", body: JSON.stringify({ path }) }),
  indexLibrary: (opts: { reindex?: boolean; book?: string } = {}) =>
    request<{ started: boolean; already_running: boolean }>("/library/index", { method: "POST", body: JSON.stringify(opts) }),
  guidebookOptions: (kind?: string, params: Record<string, string | number> = {}) =>
    request<GuidebookOptions>(`/library/options?${new URLSearchParams({ ...(kind ? { kind } : {}), ...Object.fromEntries(Object.entries(params).map(([k, v]) => [k, String(v)])) })}`),
  stopLibrary: () => request<{ stopping: boolean }>("/library/stop", { method: "POST" }),
  templates: () => request<Template[]>("/templates"),
  campaigns: () => request<CampaignSummary[]>("/campaigns"),
  campaign: (id: number) => request<Campaign>(`/campaigns/${id}`),
  createCampaign: (template_id: string, name?: string, character?: Character) =>
    request<Campaign>("/campaigns", {
      method: "POST",
      body: JSON.stringify({ template_id, name, character }),
    }),
  updateCampaign: (
    id: number,
    patch: Partial<
      Omit<Campaign, "id" | "character" | "chronicle_through" | "notebook_through" | "codex_through" | "audit" | "audit_through" | "atlas_through" | "combat" | "layout" | "adventure">
    > & {
      character?: Character;
    },
  ) =>
    request<Campaign>(`/campaigns/${id}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  deleteCampaign: (id: number) => request<void>(`/campaigns/${id}`, { method: "DELETE" }),
  messages: (id: number) => request<Message[]>(`/campaigns/${id}/messages`),
  context: (id: number) => request<ContextReport>(`/campaigns/${id}/context`),
  adventures: () => request<AdventureList>("/library/adventures"),
  adventure: (id: number) => request<AdventureStatus>(`/campaigns/${id}/adventure`),
  /** The open "What's next?" cards (no model call). */
  nextOffers: (id: number) => request<NextOffers>(`/campaigns/${id}/adventure/offers`),
  /** Open "What's next?" on request (if none is open) and have the hooks written. */
  /** `hooks: false` only builds the cards (no model call); `retry` asks again after a failed hook call. */
  makeNextOffers: (id: number, ask: boolean, opts: { hooks?: boolean; retry?: boolean } = {}) =>
    request<NextOffers>(`/campaigns/${id}/adventure/offers`, { method: "POST", body: JSON.stringify({ request: ask, ...opts }) }),
  dismissNextOffers: (id: number) => request<{ open: false }>(`/campaigns/${id}/adventure/offers/dismiss`, { method: "POST" }),
  leaveAdventure: (id: number) => request<NextOffers>(`/campaigns/${id}/adventure/leave`, { method: "POST" }),
  revision: (id: number) => request<{ revision: string }>(`/campaigns/${id}/revision`),
  map: (id: number) => request<Layout>(`/campaigns/${id}/map`),
  settled: (id: number) => request<Campaign>(`/campaigns/${id}/settled`),
  creationData: () => request<CreationData>("/srd/creation"),
  suggestBackstory: (body: { race: string; class: string; background: string; name: string; alignment: string; premise: string; current: string }) =>
    request<{ backstory: string }>("/character/backstory", { method: "POST", body: JSON.stringify(body) }),
  draftLevelPlan: (character: Character) =>
    request<LevelUpInfo>("/character/level-plan", { method: "POST", body: JSON.stringify({ character }) }),
  draftLevelUp: (character: Character, choices: Record<string, unknown>) =>
    request<{ ok: boolean; text: string; character: Character }>("/character/level-up", { method: "POST", body: JSON.stringify({ character, choices }) }),
  buildCharacter: (choices: unknown) =>
    request<Character>("/character/build", { method: "POST", body: JSON.stringify(choices) }),
  rewind: (id: number, messageId: number) =>
    request<{ deleted: number }>(`/campaigns/${id}/messages/${messageId}`, {
      method: "DELETE",
    }),
  audit: (id: number) => request<Campaign>(`/campaigns/${id}/audit`, { method: "POST" }),
  condense: (id: number) => request<Campaign>(`/campaigns/${id}/condense`, { method: "POST" }),
  sheetAction: (id: number, body: SheetActionBody) =>
    request<SheetActionResult>(`/campaigns/${id}/sheet-action`, { method: "POST", body: JSON.stringify(body) }),
  levelUpInfo: (id: number) => request<LevelUpInfo>(`/campaigns/${id}/level-up`),
  levelUp: (id: number, mode: "apply" | "resolve", choices: Record<string, unknown>) =>
    request<SheetActionResult>(`/campaigns/${id}/level-up${mode === "resolve" ? "/resolve" : ""}`, {
      method: "POST",
      body: JSON.stringify({ choices }),
    }),
  roll: (id: number, expression: string) =>
    request<Message>(`/campaigns/${id}/roll`, {
      method: "POST",
      body: JSON.stringify({ expression }),
    }),
};

/** POST and read the NDJSON event stream from a DM turn. */
export function streamTurn(
  path: string,
  body: unknown,
  onEvent: (e: TurnEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  return streamEvents<TurnEvent>(path, body, onEvent, signal);
}

/** Design a new campaign from a premise, reporting progress as the model writes it. */
export function streamGenerate(
  body: { premise: string; level: number; name?: string; character?: Character },
  onEvent: (e: GenerateEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  return streamEvents<GenerateEvent>("/campaigns/generate", body, onEvent, signal);
}

/** Design a campaign from one chapter of a library adventure. */
export function streamFromLibrary(
  body: { book: string; chapter: number; level: number; name?: string; character?: Character },
  onEvent: (e: GenerateEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  return streamEvents<GenerateEvent>("/campaigns/from-library", body, onEvent, signal);
}

async function streamEvents<T>(
  path: string,
  body: unknown,
  onEvent: (e: T) => void,
  signal: AbortSignal,
): Promise<void> {
  const resp = await fetch(`/api${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {}),
    signal,
  });
  if (!resp.ok || !resp.body) {
    let detail = resp.statusText;
    try {
      detail = (await resp.json()).detail ?? detail;
    } catch {
      /* not JSON */
    }
    throw new Error(detail);
  }
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let nl: number;
    while ((nl = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, nl).trim();
      buffer = buffer.slice(nl + 1);
      if (line) onEvent(JSON.parse(line) as T);
    }
  }
}
