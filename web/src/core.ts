export type Player = {
  id: number;
  name: string;
  telegram_id?: number;
  role: string;
  gender: string;
  aliases?: string[];
  active: number;
  groups: number[];
  events: number[];
  version: number;
};
export type Participant = Omit<Player, "telegram_id" | "version" | "events">;
export const eventTypes = [
  "Training",
  "Scrim",
  "Tournament",
  "Cohesion",
] as const;
export type TeamEvent = {
  event_type: (typeof eventTypes)[number];
  end: string | null;
  history?: {
    players: Participant[];
    groups: State["groups"];
    estimated: boolean;
  };
  id: number;
  title: string;
  location: string;
  description: string;
  start: string;
  cancelled: number;
  version: number;
  attendees?: string[];
  attendance_changes?: {
    id: number;
    player: number;
    previous_answer: string;
    answer: string;
    changed_at: number;
    seconds_before: number;
  }[];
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
  events: TeamEvent[];
  replies: Reply[];
  groups: { id: number; name: string }[];
  invites: { id: number; event: number; player: number | null }[];
};
export type Save = (action: object) => Promise<void>;
export type Panel = {
  type: "detail" | "event" | "reply" | "groups" | "player";
  event?: TeamEvent;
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
const eligible = (p: Player, e: TeamEvent) =>
  p.role === "guest"
    ? p.events.includes(e.id)
    : ["admin", "member"].includes(p.role);
export function participants(d: State, e: TeamEvent): Participant[] {
  return e.history?.players ?? d.players.filter((p) => eligible(p, e));
}
const weekdayDate = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  weekday: "long",
  day: "numeric",
  month: "short",
});
export function date(value: string) {
  return weekdayDate.format(new Date(value.slice(0, 10))).replace(",", "");
}
export function clockTime(value: string) {
  const [hour, minute] = value.split(":");
  const hours = Number(hour);
  return `${hours % 12 || 12}${minute === "00" ? "" : ":" + minute}${hours < 12 ? "am" : "pm"}`;
}
export function eventTime(e: TeamEvent) {
  const start = `${date(e.start)} ${clockTime(e.start.slice(-5))}`;
  if (!e.end) return start;
  const endTime = clockTime(e.end.slice(-5));
  const end =
    e.start.slice(0, 10) === e.end.slice(0, 10)
      ? endTime
      : `${date(e.end)} ${endTime}`;
  return start + " – " + end;
}
export function lookup(d: State) {
  const rows = new Map(d.replies.map((r) => [r.event + "-" + r.player, r]));
  return (e: TeamEvent, id = d.me) => rows.get(e.id + "-" + id);
}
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
export function send(
  action: object,
): Promise<{ code: string; invite: number } | { code?: never }> {
  return request("actions", action);
}
export function lastPage(data: State) {
  const params = new URLSearchParams(location.search);
  const page = params.get("page") || localStorage.getItem("page" + data.me);
  if (data.role === "guest") return "Events";
  if (page === "Sessions") return "Events";
  return page === "Events" || (page === "Roster" && data.role === "admin")
    ? page
    : "Matrix";
}
