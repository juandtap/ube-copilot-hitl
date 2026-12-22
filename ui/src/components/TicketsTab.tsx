import { useEffect, useMemo, useRef, useState } from "react";
import { Bot, Inbox, Lock, Save, UserCheck } from "lucide-react";
import { Badge, type BadgeProps } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Textarea } from "@/components/ui/textarea";
import type { HandoffTicket, ReasonCategory } from "@/lib/api";
import { cn } from "@/lib/utils";

const REASON_FILTERS: Array<{ value: "ALL" | ReasonCategory; label: string }> = [
  { value: "ALL", label: "Todos" },
  { value: "LOW_CONFIDENCE", label: "LOW_CONFIDENCE" },
  { value: "RULE_BLOCK", label: "RULE_BLOCK" },
  { value: "HIGH_INTENT", label: "HIGH_INTENT" },
  { value: "USER_REQUEST", label: "USER_REQUEST" },
];

function reasonBadgeVariant(category: ReasonCategory): BadgeProps["variant"] {
  switch (category) {
    case "RULE_BLOCK":
      return "destructive";
    case "HIGH_INTENT":
      return "warning";
    case "USER_REQUEST":
      return "info";
    default:
      return "secondary";
  }
}

interface TicketsTabProps {
  tickets: HandoffTicket[];
  loading: boolean;
  onTakeThread: (threadId: string) => Promise<void>;
  onReleaseThread: (threadId: string) => Promise<void>;
  onSaveEdition: (ticket: HandoffTicket, editedText: string) => Promise<void>;
}

export function TicketsTab({
  tickets,
  loading,
  onTakeThread,
  onReleaseThread,
  onSaveEdition,
}: TicketsTabProps) {
  const [filter, setFilter] = useState<"ALL" | ReasonCategory>("ALL");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [draftText, setDraftText] = useState("");
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const lastTicketIdRef = useRef<string | null>(null);
  const loadedDraftRef = useRef<string>("");
  const isDraftDirtyRef = useRef(false);
  const isDraftFocusedRef = useRef(false);

  const filteredTickets = useMemo(() => {
    if (filter === "ALL") return tickets;
    return tickets.filter((ticket) => ticket.reason_category === filter);
  }, [tickets, filter]);

  const selectedTicket = useMemo(() => {
    if (!filteredTickets.length) return null;
    return filteredTickets.find((t) => t.ticket_id === selectedId) ?? filteredTickets[0];
  }, [filteredTickets, selectedId]);

  useEffect(() => {
    if (!selectedTicket) {
      lastTicketIdRef.current = null;
      loadedDraftRef.current = "";
      isDraftDirtyRef.current = false;
      setDraftText("");
      return;
    }

    if (lastTicketIdRef.current !== selectedTicket.ticket_id) {
      lastTicketIdRef.current = selectedTicket.ticket_id;
      loadedDraftRef.current = selectedTicket.draft_reply;
      isDraftDirtyRef.current = false;
      setSelectedId(selectedTicket.ticket_id);
      setDraftText(selectedTicket.draft_reply);
      return;
    }

    // Durante el polling en el mismo ticket, no sobrescribir el borrador si el usuario está editando.
    if (!isDraftDirtyRef.current && !isDraftFocusedRef.current) {
      loadedDraftRef.current = selectedTicket.draft_reply;
      setDraftText(selectedTicket.draft_reply);
    }
  }, [selectedTicket?.ticket_id, selectedTicket?.draft_reply]);

  const isEdited =
    selectedTicket !== null && draftText.trim() !== "" && draftText !== selectedTicket.draft_reply;

  const handleAction = async (key: string, fn: () => Promise<void>) => {
    setBusyAction(key);
    try {
      await fn();
    } finally {
      setBusyAction(null);
    }
  };

  return (
    <div className="space-y-4">
      {/* Filtros rápidos por motivo */}
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs font-medium text-muted-foreground mr-1">Filtrar por motivo:</span>
        {REASON_FILTERS.map((item) => {
          const count =
            item.value === "ALL"
              ? tickets.length
              : tickets.filter((t) => t.reason_category === item.value).length;
          const active = filter === item.value;
          return (
            <button
              key={item.value}
              type="button"
              onClick={() => setFilter(item.value)}
              className={cn(
                "inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium transition-colors",
                active
                  ? "border-primary bg-primary text-primary-foreground"
                  : "border-border bg-card text-muted-foreground hover:bg-accent hover:text-foreground",
              )}
            >
              <span>{item.label}</span>
              <span
                className={cn(
                  "rounded-full px-1.5 py-0.2 text-[10px]",
                  active ? "bg-primary-foreground/20 text-primary-foreground" : "bg-muted",
                )}
              >
                {count}
              </span>
            </button>
          );
        })}
      </div>

      {loading && tickets.length === 0 ? (
        <Card>
          <CardContent className="py-12 text-center text-sm text-muted-foreground">
            Cargando tickets de relevo...
          </CardContent>
        </Card>
      ) : filteredTickets.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col items-center justify-center py-12 text-center">
            <Inbox className="h-9 w-9 text-muted-foreground/60 mb-2" />
            <p className="text-sm font-medium">Sin tickets pendientes</p>
            <p className="text-xs text-muted-foreground mt-1">
              {filter === "ALL"
                ? "Cuando un caso requiera intervención humana aparecerá aquí."
                : `No hay tickets abiertos con motivo ${filter}.`}
            </p>
          </CardContent>
        </Card>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
          {/* Lista de tickets */}
          <div className="lg:col-span-5 space-y-2.5">
            {filteredTickets.map((ticket) => {
              const active = selectedTicket?.ticket_id === ticket.ticket_id;
              return (
                <button
                  key={ticket.ticket_id}
                  type="button"
                  onClick={() => setSelectedId(ticket.ticket_id)}
                  className={cn(
                    "w-full text-left rounded-lg border p-3.5 transition-colors bg-card",
                    active
                      ? "border-primary ring-1 ring-primary/20"
                      : "border-border hover:bg-accent/50",
                  )}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <p className="text-sm font-medium truncate">
                        {ticket.program_name ?? ticket.program_id ?? "Consulta general"}
                      </p>
                      <p className="text-xs text-muted-foreground truncate mt-0.5">
                        {ticket.phone_normalized} · {ticket.thread_id}
                      </p>
                    </div>
                    <Badge variant={reasonBadgeVariant(ticket.reason_category)}>
                      {ticket.reason_category}
                    </Badge>
                  </div>
                  <p className="text-xs text-muted-foreground line-clamp-2 mt-2">
                    {ticket.lead_messages.join(" / ")}
                  </p>
                  <div className="flex items-center justify-between mt-2.5 pt-2 border-t text-[11px] text-muted-foreground">
                    <span>
                      Hilo:{" "}
                      <strong
                        className={
                          ticket.thread_state === "HUMAN_LOCKED"
                            ? "text-amber-700"
                            : "text-emerald-700"
                        }
                      >
                        {ticket.thread_state}
                      </strong>
                    </span>
                    <span>
                      Modo: {ticket.send_mode} ({ticket.status})
                    </span>
                  </div>
                </button>
              );
            })}
          </div>

          {/* Panel de detalle */}
          <div className="lg:col-span-7">
            {selectedTicket && (
              <Card>
                <CardHeader className="pb-4">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div>
                      <CardTitle>{selectedTicket.program_name ?? "Ficha del lead"}</CardTitle>
                      <CardDescription className="mt-1">
                        {selectedTicket.thread_id} · +{selectedTicket.phone_normalized}
                      </CardDescription>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge variant={reasonBadgeVariant(selectedTicket.reason_category)}>
                        {selectedTicket.reason_category}
                      </Badge>
                      <Badge
                        variant={
                          selectedTicket.thread_state === "HUMAN_LOCKED" ? "warning" : "success"
                        }
                      >
                        {selectedTicket.thread_state === "HUMAN_LOCKED" ? (
                          <Lock className="h-3 w-3 mr-1" />
                        ) : (
                          <Bot className="h-3 w-3 mr-1" />
                        )}
                        {selectedTicket.thread_state}
                      </Badge>
                    </div>
                  </div>
                </CardHeader>

                <CardContent className="space-y-5">
                  {/* Ficha del lead */}
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 rounded-md bg-muted/60 p-3 text-xs">
                    <div>
                      <p className="text-muted-foreground">program_id</p>
                      <p className="font-medium break-all mt-0.5">
                        {selectedTicket.program_id ?? "N/D"}
                      </p>
                    </div>
                    <div>
                      <p className="text-muted-foreground">Modalidad</p>
                      <p className="font-medium mt-0.5">{selectedTicket.modality ?? "N/D"}</p>
                    </div>
                    <div>
                      <p className="text-muted-foreground">Estado del hilo</p>
                      <p className="font-medium mt-0.5">{selectedTicket.thread_state}</p>
                    </div>
                    <div>
                      <p className="text-muted-foreground">Confianza</p>
                      <p className="font-medium mt-0.5">
                        {selectedTicket.confidence_score !== null
                          ? `${Math.round(selectedTicket.confidence_score * 100)}%`
                          : "N/D"}
                      </p>
                    </div>
                  </div>

                  {/* summary_3_lines */}
                  <div>
                    <h4 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground mb-2">
                      Resumen (summary_3_lines)
                    </h4>
                    <ul className="space-y-1.5 rounded-md border p-3 text-sm bg-background">
                      {selectedTicket.summary_3_lines.length > 0 ? (
                        selectedTicket.summary_3_lines.map((line, index) => (
                          <li key={index} className="flex gap-2">
                            <span className="text-muted-foreground font-medium">{index + 1}.</span>
                            <span>{line}</span>
                          </li>
                        ))
                      ) : (
                        <li className="text-muted-foreground">Sin resumen disponible.</li>
                      )}
                    </ul>
                    <p className="text-xs text-muted-foreground mt-1.5">
                      Motivo técnico: <code className="font-mono">{selectedTicket.reason}</code>
                    </p>
                  </div>

                  {/* draft_reply editable */}
                  <div>
                    <div className="flex items-center justify-between mb-2">
                      <label
                        htmlFor="draft-reply-editor"
                        className="text-xs font-semibold uppercase tracking-wide text-muted-foreground"
                      >
                        Borrador editable (draft_reply)
                      </label>
                      {isEdited && (
                        <Badge variant="warning">Editado · se enviará a curation_queue</Badge>
                      )}
                    </div>
                    <Textarea
                      id="draft-reply-editor"
                      value={draftText}
                      onFocus={() => {
                        isDraftFocusedRef.current = true;
                      }}
                      onBlur={() => {
                        isDraftFocusedRef.current = false;
                      }}
                      onChange={(event) => {
                        const nextValue = event.target.value;
                        isDraftDirtyRef.current = nextValue !== loadedDraftRef.current;
                        setDraftText(nextValue);
                      }}
                      placeholder="Edita la respuesta propuesta antes de guardarla en curation_queue..."
                      rows={5}
                    />
                  </div>

                  {/* Acciones claras */}
                  <div className="flex flex-wrap items-center gap-2 pt-1">
                    <Button
                      type="button"
                      variant="outline"
                      disabled={
                        busyAction !== null || selectedTicket.thread_state === "HUMAN_LOCKED"
                      }
                      onClick={() =>
                        handleAction("take", () => onTakeThread(selectedTicket.thread_id))
                      }
                    >
                      <UserCheck className="h-4 w-4" />
                      Tomar hilo (HUMAN_LOCKED)
                    </Button>

                    <Button
                      type="button"
                      variant="outline"
                      disabled={
                        busyAction !== null || selectedTicket.thread_state === "AUTO_ACTIVE"
                      }
                      onClick={() =>
                        handleAction("release", () => onReleaseThread(selectedTicket.thread_id))
                      }
                    >
                      <Bot className="h-4 w-4" />
                      Devolver a bot (AUTO_ACTIVE)
                    </Button>

                    <Button
                      type="button"
                      className="sm:ml-auto"
                      disabled={busyAction !== null || draftText.trim() === ""}
                      onClick={() =>
                        handleAction("save", () => onSaveEdition(selectedTicket, draftText.trim()))
                      }
                    >
                      <Save className="h-4 w-4" />
                      Guardar edición
                    </Button>
                  </div>
                </CardContent>
              </Card>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
