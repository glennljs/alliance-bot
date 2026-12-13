export type Player = {
  id: number;
  name: string;
  telegram_id?: number;
  role: string;
  gender: string;
  active: number;
  groups: number[];
  events: number[];
  version: number;
};
export type Session = {
  id: number;
  title: string;
  location: string;
  start: string;
  cancelled: number;
  version: number;
  attendees?: string[];
};
export type Reply = {
  event: number;
  player: number;
  answer: string;
  remark: string;
  arrival: string;
  departure: string;
  version: number;
};
export type State = {
  settings?: { grouping: string; version: number };
  me: number;
  role: string;
  owner: boolean;
  timezone: string;
  players: Player[];
  events: Session[];
  replies: Reply[];
  groups: { id: number; name: string }[];
  invites: { id: number; event: number; player: number | null }[];
};
export type Save = (action: object) => Promise<void>;
export type Panel = {
  type: "detail" | "event" | "reply" | "groups" | "player";
  session?: Session;
  player?: Player;
  reply?: Reply;
};
export type Open = (panel: Panel) => void;
export type Props = { data: State; open: Open };
export const labels: Record<string, string> = {
  yes: "Yes",
  limited: "0.5",
  no: "No",
  "": "Unanswered",
};
export const eligible = (p: Player, e: Session) =>
  p.role === "guest"
    ? p.events.includes(e.id)
    : ["admin", "member"].includes(p.role);
export function lookup(d: State) {
  const rows = new Map(d.replies.map((r) => [r.event + "-" + r.player, r]));
  return (e: Session, id = d.me) => rows.get(e.id + "-" + id);
}
export const date = (e: Session) =>
  new Date(e.start).toLocaleDateString("en-GB", {
    weekday: "short",
    day: "numeric",
    month: "short",
  });
export const initials = (name: string) =>
  name
    .split(/\s+/)
    .map((n) => n[0])
    .slice(0, 2)
    .join("")
    .toUpperCase();
type Telegram = {
  initData: string;
  colorScheme: string;
  ready(): void;
  expand(): void;
  onEvent: (name: string, cb: () => void) => void;
  BackButton: {
    show(): void;
    hide(): void;
    onClick(cb: () => void): void;
    offClick(cb: () => void): void;
  };
};
export const tg = (window as Window & { Telegram?: { WebApp: Telegram } })
  .Telegram?.WebApp;
function theme() {
  document.documentElement.dataset.theme = tg?.colorScheme || "light";
}
theme();
tg?.onEvent("themeChanged", theme);
tg?.ready();
tg?.expand();
export class Failure extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message);
  }
}
let token = "";
async function request(path: string, body?: object) {
  const r = await fetch("/api/" + path, {
    method: body ? "POST" : "GET",
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": crypto.randomUUID(),
      Authorization: "Bearer " + token,
    },
    body: body ? JSON.stringify(body) : undefined,
    cache: "no-store",
  });
  const result = await r.json();
  if (!r.ok) throw new Failure(result.error, r.status);
  return result;
}
export async function load(): Promise<State> {
  if (!tg?.initData)
    throw new Failure(
      "Launch Alliance from your private Telegram bot menu.",
      401,
    );
  if (!token)
    token = (await request("session", { initData: tg.initData })).token;
  return request("state");
}
export function send(action: object): Promise<{ code?: string }> {
  return request("actions", action);
}
export function lastPage(data: State) {
  const params = new URLSearchParams(location.search);
  const page = params.get("page") || localStorage.getItem("page" + data.me);
  if (data.role === "guest") return "Sessions";
  return page === "Sessions" || (page === "Roster" && data.role === "admin")
    ? page
    : "Matrix";
}
