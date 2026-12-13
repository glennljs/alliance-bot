import { useState } from "react";
import {
  Check,
  Minus,
  X,
  ChevronLeft,
  ChevronRight,
  PenLine,
  Clock3,
  UsersRound,
} from "lucide-react";
import {
  type Props,
  type Session,
  type Player,
  type Reply,
  eligible,
  lookup,
  date,
  initials,
  labels,
} from "./core";

export function Badge({ reply: r }: { reply?: Reply }) {
  const answer = r?.answer || "";
  const Icon =
    answer === "yes"
      ? Check
      : answer === "no"
        ? X
        : answer === "limited"
          ? Clock3
          : Minus;
  return (
    <span className={"status " + answer} aria-label={labels[answer]}>
      <Icon size={15} strokeWidth={2.6} />
      {answer && labels[answer]}
    </span>
  );
}
export function Name({ p }: { p: Player }) {
  return (
    <span className="person">
      <i className={"avatar a" + (p.id % 5)}>{initials(p.name)}</i>
      <span>{p.name}</span>
    </span>
  );
}
export function note(r?: Reply) {
  return [
    r?.arrival && "From " + r.arrival,
    r?.departure && "Until " + r.departure,
    r?.remark,
  ]
    .filter(Boolean)
    .join(" · ");
}
export function Matrix({ data: d, open }: Props) {
  const today = new Intl.DateTimeFormat("sv-SE", {
    timeZone: d.timezone,
  }).format(new Date());
  const events = d.events.filter((e) => !e.cancelled);
  const months = [...new Set(events.map((e) => e.start.slice(0, 7)))];
  const [month, setMonth] = useState(
    () => months.find((m) => m >= today.slice(0, 7)) || months.at(-1) || "",
  );
  const [group, setGroup] = useState(0),
    [active, setActive] = useState(true),
    [override, setBy] = useState("");
  const by = override || d.settings?.grouping || "gender";
  const selected = months.includes(month) ? month : months[0];
  const columns = events.filter((e) => e.start.startsWith(selected || ""));
  const players = d.players.filter(
    (p) =>
      (!active || p.active) &&
      (!group || p.groups.includes(group)) &&
      columns.some((e) => eligible(p, e)),
  );
  const get = lookup(d);
  const genders = [...new Set(players.map((p) => p.gender))];
  const sections = Object.groupBy(players, (p) =>
    by === "gender"
      ? p.gender
      : by === "group"
        ? d.groups
            .filter((g) => p.groups.includes(g.id))
            .map((g) => g.name)
            .join(", ") || "Ungrouped"
        : "All players",
  );
  const me = d.players.find((p) => p.id === d.me)!;
  function total(e: Session, list: Player[]) {
    const answers = list
      .filter((p) => eligible(p, e))
      .map((p) => get(e, p.id)?.answer);
    const count = answers.filter((a) => a === "yes" || a === "limited").length;
    return {
      count,
      limited: answers.filter((a) => a === "limited").length,
      blank: answers.filter((a) => !a).length,
    };
  }
  function row(p: Player) {
    const mine = p.id === d.me;
    return (
      <tr className={mine ? "mine" : ""} key={p.id}>
        <th scope="row">
          {mine ? (
            <span className="person">
              <PenLine size={17} /> Your RSVP
            </span>
          ) : (
            <Name p={p} />
          )}
        </th>
        {columns.map((e) => {
          const r = get(e, p.id);
          return (
            <td key={e.id}>
              {eligible(p, e) ? (
                <button
                  className="cell"
                  aria-label={
                    (mine ? "Edit" : p.name) +
                    " " +
                    date(e) +
                    " " +
                    labels[r?.answer || ""]
                  }
                  onClick={() =>
                    open({
                      type: mine ? "reply" : "detail",
                      session: e,
                      reply: r,
                    })
                  }
                >
                  <Badge reply={r} />
                  {note(r) && <small>{note(r)}</small>}
                </button>
              ) : (
                <span aria-label="Not invited">·</span>
              )}
            </td>
          );
        })}
      </tr>
    );
  }
  if (!events.length)
    return <p>No open sessions. Check Sessions for the schedule.</p>;
  const index = months.indexOf(selected);
  return (
    <>
      <div className="toolbar">
        <div className="month">
          <button
            aria-label="Previous month"
            disabled={!index}
            onClick={() => setMonth(months[index - 1])}
          >
            <ChevronLeft />
          </button>
          <select
            aria-label="Month"
            value={selected}
            onChange={(e) => setMonth(e.target.value)}
          >
            {months.map((m) => (
              <option key={m} value={m}>
                {new Date(m + "-01T12:00").toLocaleDateString("en-GB", {
                  month: "long",
                  year: "numeric",
                })}
              </option>
            ))}
          </select>
          <button
            aria-label="Next month"
            disabled={index === months.length - 1}
            onClick={() => setMonth(months[index + 1])}
          >
            <ChevronRight />
          </button>
        </div>
        <div className="filters">
          <select
            aria-label="Filter group"
            value={group}
            onChange={(e) => setGroup(+e.target.value)}
          >
            <option value="0">All groups</option>
            {d.groups.map((g) => (
              <option key={g.id} value={g.id}>
                {g.name}
              </option>
            ))}
          </select>
          <select
            aria-label="Group by"
            value={by}
            onChange={(e) => setBy(e.target.value)}
          >
            <option value="gender">By gender</option>
            <option value="group">By group</option>
            <option value="name">By name</option>
          </select>
          <select
            aria-label="Roster status"
            value={+active}
            onChange={(e) => setActive(!!+e.target.value)}
          >
            <option value="1">Active</option>
            <option value="0">Everyone</option>
          </select>
        </div>
      </div>
      <div className="gridwrap" key={selected}>
        <table>
          <thead>
            <tr>
              <th>
                <span className="person">
                  <UsersRound size={17} /> Players · {players.length}
                </span>
              </th>
              {columns.map((e) => (
                <th key={e.id}>
                  <button
                    className="date"
                    onClick={() => open({ type: "detail", session: e })}
                  >
                    {date(e)}
                    <small>
                      {e.start.slice(-5)} · {e.title}
                    </small>
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {row(me)}
            <tr className="totals">
              <th>
                Attending<small>Limited · Waiting</small>
              </th>
              {columns.map((e) => {
                const t = total(e, players);
                return (
                  <td key={e.id}>
                    <strong>{t.count}</strong>
                    <small>
                      {t.limited} · {t.blank}
                    </small>
                  </td>
                );
              })}
            </tr>
            {by !== "gender" &&
              genders.map((g) => (
                <tr className="section" key={g}>
                  <th>{g}</th>
                  {columns.map((e) => (
                    <td key={e.id}>
                      {
                        total(
                          e,
                          players.filter((p) => p.gender === g),
                        ).count
                      }
                    </td>
                  ))}
                </tr>
              ))}
            {Object.entries(sections).map(([name, list]) => (
              <Section
                key={name}
                name={name}
                list={list!}
                columns={columns}
                total={total}
                me={d.me}
                row={row}
              />
            ))}
          </tbody>
        </table>
      </div>
      <div className="legend">
        0.5 counts as one limited attendee. A dash means unanswered. Totals
        follow filters.
      </div>
    </>
  );
}
function Section({
  name,
  list,
  columns,
  total,
  me,
  row,
}: {
  name: string;
  list: Player[];
  columns: Session[];
  total: (e: Session, l: Player[]) => { count: number };
  me: number;
  row: (p: Player) => React.ReactNode;
}) {
  return (
    <>
      <tr className="section">
        <th>
          {name} · {list.length}
        </th>
        {columns.map((e) => (
          <td key={e.id}>{total(e, list).count}</td>
        ))}
      </tr>
      {list.filter((p) => p.id !== me).map(row)}
    </>
  );
}
