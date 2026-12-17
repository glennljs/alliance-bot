import { useEffect, useState, useRef } from "react";
import { createRoot } from "react-dom/client";
import {
  QueryClient,
  QueryClientProvider,
  useQuery,
} from "@tanstack/react-query";
import { CalendarDays, Grid2X2, UsersRound, X, Plus } from "lucide-react";
import {
  type State,
  type Panel,
  load,
  send,
  tg,
  lastPage,
  Failure,
  initials,
} from "./core";
import { Matrix } from "./Matrix";
import { Events, Detail, Editor, RSVP } from "./Events";
import { Roster, Groups, PlayerForm } from "./Roster";
import "./style.css";

const client = new QueryClient();
const brand = (
  <span className="brand">
    <svg width="36" height="32" viewBox="0 0 36 32" aria-hidden="true">
      <path
        fill="currentColor"
        d="M0 29 19 2h8l8 27h-8L21 10 8 29ZM12 29l8-12 4 12Z"
      />
    </svg>
    ALLIANCE
  </span>
);
function App() {
  const q = useQuery({
    queryKey: ["team"],
    queryFn: load,
    retry: false,
    refetchInterval: 15000,
    refetchOnWindowFocus: "always",
  });
  const denied =
    q.error instanceof Failure && [401, 403].includes(q.error.status);
  if (!q.data || denied)
    return (
      <main className="welcome">
        {brand}
        <h1>{q.error ? "Alliance access" : "Opening Alliance…"}</h1>
        {q.error && (
          <>
            <p>
              {q.error instanceof Failure && q.error.status === 403
                ? "Send /register in the Alliance bot chat to apply or check your registration. If you’re a guest, enter your invitation below."
                : q.error.message}
            </p>
            {q.error instanceof Failure && q.error.status === 403 && (
              <Join refresh={q.refetch} />
            )}
            <button onClick={() => q.refetch()}>Refresh</button>
          </>
        )}
      </main>
    );
  return <Team data={q.data} refresh={q.refetch} offline={!!q.error} />;
}
function Join({ refresh }: { refresh: () => void }) {
  const [error, set] = useState("");
  return (
    <form
      onSubmit={async (e) => {
        e.preventDefault();
        try {
          await send({
            kind: "redeem",
            code: new FormData(e.currentTarget).get("code"),
          });
          refresh();
        } catch {
          set("Invitation unavailable");
        }
      }}
    >
      <label>
        Invitation code
        <input name="code" required />
      </label>
      <button>Join event</button>
      {error}
    </form>
  );
}
function Team({
  data: d,
  refresh,
  offline,
}: {
  data: State;
  refresh: () => Promise<unknown>;
  offline: boolean;
}) {
  const [page, change] = useState(() => lastPage(d));
  const [panel, set] = useState<Panel | undefined>(() => {
    const event = d.events.find(
      (e) => e.id === Number(new URLSearchParams(location.search).get("event")),
    );
    return event ? { type: "detail", event } : undefined;
  });
  const [error, warn] = useState(""),
    [issued, show] = useState<{ code: string; invite: number }>(),
    [busy, wait] = useState(false);
  const generation = useRef(0);
  const dialog = useRef<HTMLDialogElement>(null);
  const admin = d.role === "admin",
    guest = d.role === "guest";
  const tabs = [
    { name: "Matrix", Icon: Grid2X2 },
    { name: "Events", Icon: CalendarDays },
    ...(admin ? [{ name: "Roster", Icon: UsersRound }] : []),
  ];
  // A delayed response belongs to its invitation, even after switching dialogs.
  const code =
    issued &&
    admin &&
    panel?.type === "detail" &&
    d.invites.some(
      (i) =>
        i.id === issued.invite &&
        i.event === panel.event?.id &&
        i.player === null,
    )
      ? issued.code
      : "";
  function open(p?: Panel) {
    generation.current++;
    warn("");
    if (code || !admin) show(undefined);
    set(p);
  }
  const event = d.events.find((e) => e.id === panel?.event?.id);
  useEffect(() => {
    if (
      (panel?.event && !event) ||
      (!admin && ["groups", "player", "event"].includes(panel?.type || ""))
    )
      open();
    if ((!admin && page === "Roster") || (guest && page !== "Events"))
      change("Events");
  }, [d]);
  useEffect(() => {
    const back = () => open();
    if (panel) {
      dialog.current?.showModal();
      tg?.BackButton.show();
      tg?.BackButton.onClick(back);
    } else tg?.BackButton.hide();
    return () => {
      tg?.BackButton.offClick(back);
      tg?.BackButton.hide();
    };
  }, [panel, code]);
  async function save(action: object) {
    if (busy) return;
    const origin = generation.current;
    wait(true);
    warn("");
    try {
      const result = await send(action);
      await refresh();
      if (result.code) show(result);
      else if (origin === generation.current && panel?.type !== "detail")
        open();
    } catch (e) {
      if (origin !== generation.current) return;
      if (e instanceof Failure && [401, 403, 409].includes(e.status)) {
        await refresh();
        if (origin !== generation.current) return;
        open();
      }
      warn(e instanceof Error ? e.message : "Save failed. Please refresh.");
    } finally {
      wait(false);
    }
  }
  const props = { data: d, open };
  const me = d.players.find((p) => p.id === d.me);
  const alert = error && (
    <p role="alert" className="danger">
      {error}
    </p>
  );
  return (
    <>
      <header>
        <div>
          {brand}
          {!guest && (
            <nav>
              {tabs.map(({ name, Icon }) => (
                <button
                  key={name}
                  aria-pressed={page === name}
                  onClick={() => {
                    change(name);
                    localStorage.setItem("page" + d.me, name);
                    warn("");
                  }}
                >
                  <Icon size={17} />
                  {name}
                </button>
              ))}
            </nav>
          )}
          <span className="account">
            {me?.name || "Guest"}
            <i className="avatar">{initials(me?.name || "G")}</i>
          </span>
        </div>
      </header>
      <main>
        <div className="heading">
          <h1>
            {guest ? "Invited events" : page === "Matrix" ? "Attendance" : page}
          </h1>
          {admin && page === "Matrix" && (
            <button className="primary" onClick={() => open({ type: "event" })}>
              <Plus size={18} />
              New event
            </button>
          )}
        </div>
        {offline && <p role="alert">Connection lost. Showing last update.</p>}
        {!panel && alert}
        {guest && (
          <details>
            <summary>Join another event</summary>
            <Join refresh={refresh} />
          </details>
        )}
        {page === "Matrix" && !guest ? (
          <Matrix {...props} />
        ) : page === "Roster" && admin ? (
          <Roster {...props} />
        ) : (
          <Events {...props} />
        )}
      </main>
      {panel && (
        <dialog key={panel.type} ref={dialog} onCancel={() => open()}>
          <button className="close" aria-label="Close" onClick={() => open()}>
            <X />
          </button>
          {alert}
          <fieldset disabled={busy}>
            {panel.type === "detail" && event && (
              <Detail {...props} event={event} save={save} code={code} />
            )}
            {panel.type === "reply" && panel.event && event && (
              <RSVP event={panel.event} reply={panel.reply} save={save} />
            )}
            {panel.type === "event" && admin && (
              <Editor event={panel.event} zone={d.timezone} save={save} />
            )}
            {panel.type === "player" && admin && (
              <PlayerForm data={d} player={panel.player!} save={save} />
            )}
            {panel.type === "groups" && admin && (
              <Groups data={d} save={save} />
            )}
          </fieldset>
        </dialog>
      )}
    </>
  );
}
createRoot(document.getElementById("root")!).render(
  <QueryClientProvider client={client}>
    <App />
  </QueryClientProvider>,
);
