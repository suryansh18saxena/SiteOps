"use client";

import { useCallback, useMemo, useRef, useState } from "react";
import useSWR from "swr";
import { GridLayout, useContainerWidth, type Layout, type LayoutItem } from "react-grid-layout";
import {
  Check,
  ChevronDown,
  Copy,
  GripVertical,
  LayoutDashboard,
  MoreHorizontal,
  Pencil,
  Plus,
  RotateCcw,
  Settings2,
  Star,
  Trash2,
} from "lucide-react";
import { apiFetch } from "@/lib/api";
import { fetchJson, useFleet } from "@/lib/hooks";
import { TIME_RANGES } from "@/lib/metrics";
import type { DashboardWidget, GridItem, Me, SavedDashboard, TimeRange } from "@/lib/types";
import { Button, Card, cn, EmptyState, Field, IconButton, Input, Menu, MenuItem, Modal, Segmented } from "../ui";
import { getWidgetDef, PRESETS, seedDashboard, WIDGETS, type WidgetCtx } from "./widgets";

const COLS = { lg: 12, md: 6, xs: 1 } as const;
type Breakpoint = keyof typeof COLS;
const breakpointFor = (width: number): Breakpoint => (width >= 900 ? "lg" : width >= 560 ? "md" : "xs");
const ROW_HEIGHT = 40;
const MARGIN: [number, number] = [12, 12];

type Layouts = { lg: GridItem[] };
type SaveState = "idle" | "saving" | "saved" | "error" | "local";

function newId(type: string, taken: Set<string>): string {
  let n = 1;
  while (taken.has(`${type}-${n}`)) n += 1;
  return `${type}-${n}`;
}

function clean(items: readonly LayoutItem[]): GridItem[] {
  return items.map(({ i, x, y, w, h }) => ({
    i,
    x: Math.max(0, Math.round(x)),
    y: Math.max(0, Math.min(1000, Math.round(y))),
    w: Math.max(1, Math.round(w)),
    h: Math.max(1, Math.round(h)),
  }));
}

/** lg is the source of truth; narrower layouts are derived so mobile order follows desktop order. */
function derive(widgets: DashboardWidget[], lg: GridItem[]) {
  const byId = new Map(lg.map((l) => [l.i, l]));
  const ordered = widgets
    .map((w, idx) => ({ w, l: byId.get(w.id) ?? { i: w.id, x: 0, y: 999 + idx, w: 6, h: 6 } }))
    .sort((a, b) => a.l.y - b.l.y || a.l.x - b.l.x);

  const lgFull: LayoutItem[] = ordered.map(({ w, l }) => {
    const def = getWidgetDef(w.type);
    return { ...l, minW: def?.size.minW, minH: def?.size.minH };
  });

  let x = 0;
  let y = 0;
  let rowH = 0;
  const md: LayoutItem[] = ordered.map(({ w, l }) => {
    const def = getWidgetDef(w.type);
    const width = l.w >= 6 || (def?.size.minW ?? 0) > 3 ? 6 : 3;
    if (x + width > 6) {
      x = 0;
      y += rowH;
      rowH = 0;
    }
    const item = { i: l.i, x, y, w: width, h: l.h, minH: def?.size.minH };
    x += width;
    rowH = Math.max(rowH, l.h);
    return item;
  });

  let yy = 0;
  const xs: LayoutItem[] = ordered.map(({ w, l }) => {
    const h = getWidgetDef(w.type)?.size.mobileH ?? l.h;
    const item = { i: l.i, x: 0, y: yy, w: 1, h };
    yy += h;
    return item;
  });

  return { lg: lgFull, md, xs };
}

/* ======================================================================= */

export default function Dashboard({ me }: { me: Me }) {
  const { data: fleet } = useFleet();
  const { data: dashboards, error: listError, mutate: mutateList } = useSWR<SavedDashboard[]>(
    "/api/dashboards/",
    fetchJson,
    { revalidateOnFocus: false },
  );
  const localOnly = Boolean(listError);

  const [activeId, setActiveId] = useState<number | null>(() => {
    try {
      return Number(window.localStorage.getItem("siteops.dashboard")) || null;
    } catch {
      return null;
    }
  });
  const [widgets, setWidgets] = useState<DashboardWidget[]>([]);
  const [layouts, setLayouts] = useState<Layouts>({ lg: [] });
  const [name, setName] = useState("Overview");
  const [loadedId, setLoadedId] = useState<number | "local" | null>(null);
  const [editing, setEditing] = useState(false);
  const [range, setRange] = useState<TimeRange>(() => {
    try {
      const saved = window.localStorage.getItem("siteops.range");
      return TIME_RANGES.some((r) => r.value === saved) ? (saved as TimeRange) : "1h";
    } catch {
      return "1h";
    }
  });
  const [saveState, setSaveState] = useState<SaveState>("idle");
  const [adding, setAdding] = useState(false);
  const [configuring, setConfiguring] = useState<string | null>(null);
  const [renaming, setRenaming] = useState(false);

  const { width, containerRef, mounted } = useContainerWidth();
  const breakpoint = breakpointFor(width);
  const saveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  /* ---- pick + load the active dashboard ---- */
  const active = useMemo(() => {
    if (!dashboards?.length) return undefined;
    return dashboards.find((d) => d.id === activeId) ?? dashboards.find((d) => d.is_default) ?? dashboards[0];
  }, [dashboards, activeId]);

  // Load the selected dashboard into local working state when it changes
  // (adjusted during render rather than in an effect).
  const loadKey = active?.id ?? (localOnly ? "local" : null);
  if (loadKey !== null && loadKey !== loadedId) {
    const seed = seedDashboard(me);
    const fromServer = active && active.widgets.length > 0;
    setWidgets(fromServer ? active.widgets : seed.widgets);
    setLayouts({ lg: fromServer ? (active.layouts?.lg ?? []) : seed.lg });
    setName(active?.name ?? "Overview");
    setLoadedId(loadKey);
    setEditing(false);
    setSaveState(localOnly ? "local" : "idle");
  }

  /* ---- persistence ---- */
  const persist = useCallback(
    (patch: Partial<Pick<SavedDashboard, "widgets" | "layouts" | "name" | "is_default">>, immediate = false) => {
      if (!active || localOnly) return;
      if (saveTimer.current) clearTimeout(saveTimer.current);
      const run = async () => {
        setSaveState("saving");
        const res = await apiFetch(`/api/dashboards/${active.id}/`, {
          method: "PATCH",
          body: JSON.stringify(patch),
        }).catch(() => null);
        if (res?.ok) {
          setSaveState("saved");
          mutateList();
        } else {
          setSaveState("error");
        }
      };
      if (immediate) void run();
      else saveTimer.current = setTimeout(run, 700);
    },
    [active, localOnly, mutateList],
  );

  const updateWidgets = (next: DashboardWidget[], nextLg: GridItem[] = layouts.lg) => {
    setWidgets(next);
    setLayouts({ lg: nextLg });
    persist({ widgets: next, layouts: { lg: nextLg } });
  };

  const onLayoutChange = (current: Layout) => {
    if (!editing || breakpoint !== "lg") return;
    const lg = clean(current);
    const same =
      lg.length === layouts.lg.length &&
      lg.every((l) => {
        const o = layouts.lg.find((x) => x.i === l.i);
        return o && o.x === l.x && o.y === l.y && o.w === l.w && o.h === l.h;
      });
    if (same) return;
    setLayouts({ lg });
    persist({ widgets, layouts: { lg } });
  };

  /* ---- widget operations ---- */
  const addWidget = (type: string, config?: Record<string, unknown>) => {
    const def = getWidgetDef(type);
    if (!def) return;
    const id = newId(type, new Set(widgets.map((w) => w.id)));
    const bottom = layouts.lg.reduce((m, l) => Math.max(m, l.y + l.h), 0);
    const widget = { id, type, config: { ...def.defaultConfig, ...config } };
    updateWidgets([...widgets, widget], [...layouts.lg, { i: id, x: 0, y: bottom, w: def.size.w, h: def.size.h }]);
    setAdding(false);
    setEditing(true);
    if (def.Editor && !config) setConfiguring(id);
  };

  const removeWidget = (id: string) =>
    updateWidgets(
      widgets.filter((w) => w.id !== id),
      layouts.lg.filter((l) => l.i !== id),
    );

  const duplicateWidget = (id: string) => {
    const src = widgets.find((w) => w.id === id);
    const srcL = layouts.lg.find((l) => l.i === id);
    if (!src || !srcL) return;
    const nid = newId(src.type, new Set(widgets.map((w) => w.id)));
    const bottom = layouts.lg.reduce((m, l) => Math.max(m, l.y + l.h), 0);
    updateWidgets([...widgets, { ...src, id: nid }], [...layouts.lg, { ...srcL, i: nid, y: bottom }]);
  };

  const setWidgetConfig = (id: string, config: Record<string, unknown>) =>
    updateWidgets(widgets.map((w) => (w.id === id ? { ...w, config } : w)));

  const resetLayout = () => {
    const seed = seedDashboard(me);
    updateWidgets(seed.widgets, seed.lg);
  };

  /* ---- dashboard operations ---- */
  const selectDashboard = (id: number) => {
    setActiveId(id);
    try {
      window.localStorage.setItem("siteops.dashboard", String(id));
    } catch {
      /* ignore */
    }
  };

  const createDashboard = async () => {
    const res = await apiFetch("/api/dashboards/", {
      method: "POST",
      body: JSON.stringify({ name: `Dashboard ${(dashboards?.length ?? 0) + 1}`, widgets: [], layouts: {} }),
    }).catch(() => null);
    if (!res?.ok) return setSaveState("error");
    const created = (await res.json()) as SavedDashboard;
    await mutateList();
    selectDashboard(created.id);
    setLoadedId(null);
  };

  const deleteDashboard = async () => {
    if (!active || !window.confirm(`Delete dashboard "${active.name}"? This can't be undone.`)) return;
    await apiFetch(`/api/dashboards/${active.id}/`, { method: "DELETE" }).catch(() => null);
    setActiveId(null);
    setLoadedId(null);
    await mutateList();
  };

  const makeDefault = () => {
    if (active) persist({ is_default: true }, true);
  };

  const changeRange = (r: TimeRange) => {
    setRange(r);
    try {
      window.localStorage.setItem("siteops.range", r);
    } catch {
      /* ignore */
    }
  };

  const ctx: WidgetCtx = { fleet, me, range };
  const derived = useMemo(() => derive(widgets, layouts.lg), [widgets, layouts.lg]);
  const canDrag = editing && breakpoint === "lg";
  const configuringWidget = widgets.find((w) => w.id === configuring);
  const configuringDef = configuringWidget ? getWidgetDef(configuringWidget.type) : undefined;

  /* ---- render ---- */
  return (
    <div>
      {/* toolbar */}
      <div className="mb-5 flex flex-wrap items-center gap-2">
        <Menu
          align="left"
          trigger={(p) => (
            <button type="button" {...p} className="flex min-w-0 items-center gap-2 rounded-lg px-1 py-1 text-left hover:bg-surface-2">
              <h1 className="truncate text-xl font-semibold tracking-tight text-fg sm:text-2xl">{name}</h1>
              <ChevronDown className="h-4 w-4 shrink-0 text-muted" />
            </button>
          )}
        >
          {(close) => (
            <>
              {(dashboards ?? []).map((d) => (
                <MenuItem
                  key={d.id}
                  active={d.id === active?.id}
                  icon={d.id === active?.id ? <Check className="h-4 w-4 text-accent" /> : <LayoutDashboard className="h-4 w-4" />}
                  onClick={() => {
                    close();
                    selectDashboard(d.id);
                  }}
                >
                  <span className="flex items-center gap-1.5">
                    {d.name}
                    {d.is_default && <Star className="h-3 w-3 text-muted" aria-label="default" />}
                  </span>
                </MenuItem>
              ))}
              {!localOnly && (
                <>
                  <div className="my-1 border-t border-line" />
                  <MenuItem icon={<Plus className="h-4 w-4" />} onClick={() => { close(); void createDashboard(); }}>
                    New dashboard
                  </MenuItem>
                  <MenuItem icon={<Pencil className="h-4 w-4" />} onClick={() => { close(); setRenaming(true); }}>
                    Rename
                  </MenuItem>
                  {!active?.is_default && (
                    <MenuItem icon={<Star className="h-4 w-4" />} onClick={() => { close(); makeDefault(); }}>
                      Make default
                    </MenuItem>
                  )}
                  <MenuItem icon={<Trash2 className="h-4 w-4" />} danger onClick={() => { close(); void deleteDashboard(); }}>
                    Delete dashboard
                  </MenuItem>
                </>
              )}
            </>
          )}
        </Menu>

        <SaveIndicator state={saveState} />

        <div className="ml-auto flex flex-wrap items-center gap-2">
          <Segmented label="Time range" value={range} onChange={changeRange} options={TIME_RANGES.map((r) => ({ value: r.value, label: r.label }))} />
          {editing ? (
            <>
              <Button onClick={() => setAdding(true)}>
                <Plus className="h-4 w-4" /> Add widget
              </Button>
              <Menu
                trigger={(p) => (
                  <IconButton label="More layout options" {...p} className="border border-line-strong bg-surface-2">
                    <MoreHorizontal className="h-4 w-4" />
                  </IconButton>
                )}
              >
                {(close) => (
                  <MenuItem icon={<RotateCcw className="h-4 w-4" />} onClick={() => { close(); if (window.confirm("Replace this dashboard with the default widgets?")) resetLayout(); }}>
                    Reset to default widgets
                  </MenuItem>
                )}
              </Menu>
              <Button variant="primary" onClick={() => setEditing(false)}>
                <Check className="h-4 w-4" /> Done
              </Button>
            </>
          ) : (
            <Button onClick={() => setEditing(true)}>
              <Settings2 className="h-4 w-4" /> Customize
            </Button>
          )}
        </div>
      </div>

      {editing && (
        <p className="mb-3 rounded-lg border border-accent/30 bg-accent/10 px-3 py-2 text-sm text-fg-2">
          {breakpoint === "lg"
            ? "Drag widgets by their handle, resize from the bottom-right corner. Changes save automatically."
            : "Add, configure or remove widgets here. Rearranging works on a wider screen — the phone layout follows the desktop order."}
        </p>
      )}

      {/* grid */}
      <div ref={containerRef}>
        {mounted && loadedId !== null && widgets.length > 0 && (
          <GridLayout
            key={breakpoint}
            width={width}
            layout={derived[breakpoint]}
            gridConfig={{ cols: COLS[breakpoint], rowHeight: ROW_HEIGHT, margin: MARGIN, containerPadding: [0, 0] }}
            dragConfig={{ enabled: canDrag, handle: ".widget-drag", threshold: 3 }}
            resizeConfig={{ enabled: canDrag, handles: ["se"] }}
            onLayoutChange={onLayoutChange}
            className={cn(!canDrag && "grid-static")}
          >
            {widgets.map((w) => {
              const def = getWidgetDef(w.type);
              const config = { ...(def?.defaultConfig ?? {}), ...(w.config ?? {}) };
              return (
                <div key={w.id}>
                  <Card className={cn("flex h-full flex-col overflow-hidden", editing && "ring-1 ring-line-strong")}>
                    <div className="flex items-center gap-1 px-3 pt-2.5">
                      {canDrag && (
                        <span className="widget-drag -ml-1 flex h-7 w-6 cursor-grab items-center justify-center text-muted active:cursor-grabbing" title="Drag to move">
                          <GripVertical className="h-4 w-4" />
                        </span>
                      )}
                      <div className="min-w-0 flex-1 py-0.5">
                        <h3 className="truncate text-sm font-medium text-fg">{def ? def.title(config, ctx) : w.type}</h3>
                        {def?.subtitle?.(config, ctx) && <p className="truncate text-xs text-muted">{def.subtitle(config, ctx)}</p>}
                      </div>
                      {editing && (
                        <Menu
                          trigger={(p) => (
                            <IconButton label="Widget options" {...p}>
                              <MoreHorizontal className="h-4 w-4" />
                            </IconButton>
                          )}
                        >
                          {(close) => (
                            <>
                              {def?.Editor && (
                                <MenuItem icon={<Settings2 className="h-4 w-4" />} onClick={() => { close(); setConfiguring(w.id); }}>
                                  Configure
                                </MenuItem>
                              )}
                              <MenuItem icon={<Copy className="h-4 w-4" />} onClick={() => { close(); duplicateWidget(w.id); }}>
                                Duplicate
                              </MenuItem>
                              <MenuItem icon={<Trash2 className="h-4 w-4" />} danger onClick={() => { close(); removeWidget(w.id); }}>
                                Remove
                              </MenuItem>
                            </>
                          )}
                        </Menu>
                      )}
                    </div>
                    <div className="min-h-0 flex-1 overflow-auto px-3 pb-3 pt-2">
                      {def ? <def.Component config={config} ctx={ctx} /> : <p className="text-sm text-muted">Unknown widget type.</p>}
                    </div>
                  </Card>
                </div>
              );
            })}
          </GridLayout>
        )}
        {loadedId !== null && widgets.length === 0 && (
          <Card>
            <EmptyState
              icon={<LayoutDashboard className="h-8 w-8" />}
              title="This dashboard is empty"
              description="Add the charts and panels you want to watch."
              action={
                <div className="flex gap-2">
                  <Button variant="primary" onClick={() => setAdding(true)}>
                    <Plus className="h-4 w-4" /> Add widget
                  </Button>
                  <Button onClick={resetLayout}>Use default layout</Button>
                </div>
              }
            />
          </Card>
        )}
      </div>

      <AddWidgetDialog open={adding} onClose={() => setAdding(false)} onAdd={addWidget} me={me} />

      <Modal
        open={Boolean(configuringWidget && configuringDef?.Editor)}
        onClose={() => setConfiguring(null)}
        title={configuringDef ? `Configure: ${configuringDef.name}` : "Configure"}
        footer={
          <Button variant="primary" onClick={() => setConfiguring(null)}>
            Done
          </Button>
        }
      >
        {configuringWidget && configuringDef?.Editor && (
          <configuringDef.Editor
            config={{ ...configuringDef.defaultConfig, ...(configuringWidget.config ?? {}) }}
            onChange={(c) => setWidgetConfig(configuringWidget.id, c)}
            ctx={ctx}
          />
        )}
      </Modal>

      <RenameDialog
        key={renaming ? "open" : "closed"}
        open={renaming}
        initial={name}
        onClose={() => setRenaming(false)}
        onSave={(n) => {
          setName(n);
          setRenaming(false);
          persist({ name: n }, true);
        }}
      />
    </div>
  );
}

/* ======================================================================= */

function SaveIndicator({ state }: { state: SaveState }) {
  const text: Record<SaveState, string | null> = {
    idle: null,
    saving: "Saving…",
    saved: "Saved",
    error: "Couldn't save — check your connection",
    local: "Layout can't be saved right now (dashboards API unavailable)",
  };
  if (!text[state]) return null;
  return (
    <span className={cn("text-xs", state === "error" || state === "local" ? "text-warning" : "text-muted")} role="status">
      {text[state]}
    </span>
  );
}

function AddWidgetDialog({
  open,
  onClose,
  onAdd,
  me,
}: {
  open: boolean;
  onClose: () => void;
  onAdd: (type: string, config?: Record<string, unknown>) => void;
  me: Me;
}) {
  return (
    <Modal open={open} onClose={onClose} title="Add widget" description="Pick a ready-made chart, or a widget type to configure yourself." size="lg">
      <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-muted">Quick charts</h3>
      <div className="mb-6 grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
        {PRESETS.map((p) => (
          <button
            key={p.label}
            type="button"
            onClick={() => onAdd(p.type, p.config)}
            className="flex items-center gap-2 rounded-lg border border-line bg-surface-2 px-3 py-2.5 text-left text-sm text-fg-2 transition-colors hover:border-accent/60 hover:text-fg"
          >
            <p.icon className="h-4 w-4 shrink-0 text-accent" />
            <span className="truncate">{p.label}</span>
          </button>
        ))}
      </div>
      <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-muted">Widget types</h3>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        {WIDGETS.filter((w) => !w.adminOnly || me.role === "admin").map((w) => (
          <button
            key={w.type}
            type="button"
            onClick={() => onAdd(w.type)}
            className="flex items-start gap-3 rounded-xl border border-line bg-surface-2 p-3 text-left transition-colors hover:border-accent/60"
          >
            <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-surface-3 text-accent">
              <w.icon className="h-4 w-4" />
            </span>
            <span className="min-w-0">
              <span className="block text-sm font-medium text-fg">{w.name}</span>
              <span className="mt-0.5 block text-xs text-muted">{w.description}</span>
            </span>
          </button>
        ))}
      </div>
    </Modal>
  );
}

function RenameDialog({
  open,
  initial,
  onClose,
  onSave,
}: {
  open: boolean;
  initial: string;
  onClose: () => void;
  onSave: (name: string) => void;
}) {
  const [value, setValue] = useState(initial);
  const valid = value.trim().length > 0;
  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Rename dashboard"
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" disabled={!valid} onClick={() => onSave(value.trim())}>
            Save
          </Button>
        </>
      }
    >
      <Field label="Name">
        {(id) => (
          <Input
            id={id}
            value={value}
            maxLength={100}
            autoFocus
            onChange={(e) => setValue(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && valid && onSave(value.trim())}
          />
        )}
      </Field>
    </Modal>
  );
}
