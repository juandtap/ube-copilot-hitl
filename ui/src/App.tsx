import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type Dispatch,
  type SetStateAction,
} from "react";
import { AlertCircle, CheckCircle2, RefreshCw } from "lucide-react";
import { ApiKeyForm } from "@/components/ApiKeyForm";
import { CurationTab } from "@/components/CurationTab";
import { TicketsTab } from "@/components/TicketsTab";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  api,
  apiKeyStore,
  UnauthorizedError,
  type ApprovedFAQ,
  type CurationItem,
  type HandoffTicket,
} from "@/lib/api";

const POLL_INTERVAL_MS = 5000;

function setIfChanged<T>(setter: Dispatch<SetStateAction<T[]>>, next: T[]): void {
  setter((prev) => {
    if (prev.length === next.length && JSON.stringify(prev) === JSON.stringify(next)) {
      return prev;
    }
    return next;
  });
}

function formatRelativeUpdate(lastUpdatedAt: number | null, now: number): string {
  if (lastUpdatedAt === null) return "Sincronizando...";
  const elapsedSec = Math.max(0, Math.floor((now - lastUpdatedAt) / 1000));
  if (elapsedSec < 5) return "Actualizado hace unos segundos";
  if (elapsedSec < 60) return `Actualizado hace ${elapsedSec} s`;
  const elapsedMin = Math.floor(elapsedSec / 60);
  return `Actualizado hace ${elapsedMin} min`;
}

function PollingStatus({
  lastUpdatedAt,
  isTabVisible,
  hasError,
}: {
  lastUpdatedAt: number | null;
  isTabVisible: boolean;
  hasError: boolean;
}) {
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const timerId = window.setInterval(() => {
      setNow(Date.now());
    }, 1000);
    return () => window.clearInterval(timerId);
  }, []);

  const label = !isTabVisible
    ? "Auto-refresco en pausa"
    : hasError
      ? "Error al actualizar"
      : formatRelativeUpdate(lastUpdatedAt, now);

  const dotClass = !isTabVisible
    ? "bg-muted-foreground/50"
    : hasError
      ? "bg-amber-500"
      : "bg-emerald-500";

  return (
    <span
      className="hidden sm:inline-flex items-center gap-1.5 text-xs text-muted-foreground whitespace-nowrap"
      title={
        lastUpdatedAt !== null
          ? `Última actualización: ${new Date(lastUpdatedAt).toLocaleTimeString()}`
          : "Esperando primera sincronización"
      }
      aria-live="polite"
    >
      <span className={`h-1.5 w-1.5 rounded-full shrink-0 ${dotClass}`} />
      <span>{label}</span>
    </span>
  );
}

export function App() {
  const [hasKey, setHasKey] = useState(() => apiKeyStore.get() !== "");
  const [keyRejected, setKeyRejected] = useState(false);

  const handleKey = (key: string) => {
    apiKeyStore.set(key);
    setKeyRejected(false);
    setHasKey(true);
  };

  const handleUnauthorized = useCallback(() => {
    apiKeyStore.clear();
    setKeyRejected(true);
    setHasKey(false);
  }, []);

  if (!hasKey) {
    return <ApiKeyForm rejected={keyRejected} onSubmit={handleKey} />;
  }
  return <Console onUnauthorized={handleUnauthorized} />;
}

function Console({ onUnauthorized }: { onUnauthorized: () => void }) {
  const [tickets, setTickets] = useState<HandoffTicket[]>([]);
  const [curationItems, setCurationItems] = useState<CurationItem[]>([]);
  const [faqs, setFaqs] = useState<ApprovedFAQ[]>([]);
  const [loading, setLoading] = useState(true);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null);
  const [isTabVisible, setIsTabVisible] = useState(() =>
    typeof document === "undefined" ? true : document.visibilityState === "visible",
  );
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const inFlightRef = useRef(false);
  const mutationSeqRef = useRef(0);

  const loadAll = useCallback(
    async (options: { background?: boolean; manual?: boolean } = {}) => {
      const { background = false, manual = false } = options;

      if (inFlightRef.current) {
        return;
      }

      inFlightRef.current = true;
      const requestMutationSeq = mutationSeqRef.current;

      if (manual) {
        setIsRefreshing(true);
        setError(null);
      } else if (!background) {
        setLoading(true);
        setError(null);
      }

      try {
        const [openTickets, pendingItems, approvedFaqs] = await Promise.all([
          api.listOpenTickets(),
          api.listPendingCuration(),
          api.listApprovedFaqs(),
        ]);

        // Evitar sobrescribir cambios locales recientes con una respuesta de polling obsoleta.
        if (background && mutationSeqRef.current !== requestMutationSeq) {
          return;
        }

        setIfChanged(setTickets, openTickets);
        setIfChanged(setCurationItems, pendingItems);
        setIfChanged(setFaqs, approvedFaqs);
        setLastUpdatedAt(Date.now());
        setError((prev) => (prev === null ? prev : null));
      } catch (err) {
        if (err instanceof UnauthorizedError) {
          onUnauthorized();
          return;
        }
        const message =
          err instanceof Error
            ? err.message
            : "No se pudo conectar con la API de FastAPI.";
        setError((prev) => (prev === message ? prev : message));
      } finally {
        inFlightRef.current = false;
        if (manual) {
          setIsRefreshing(false);
        } else if (!background) {
          setLoading(false);
        }
      }
    },
    [onUnauthorized],
  );

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  useEffect(() => {
    const handleVisibilityChange = () => {
      const visible = document.visibilityState === "visible";
      setIsTabVisible(visible);
      if (visible) {
        void loadAll({ background: true });
      }
    };

    document.addEventListener("visibilitychange", handleVisibilityChange);

    const intervalId = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        void loadAll({ background: true });
      }
    }, POLL_INTERVAL_MS);

    return () => {
      window.clearInterval(intervalId);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, [loadAll]);

  const showNotice = (message: string) => {
    setNotice(message);
    window.setTimeout(() => setNotice(null), 4000);
  };

  const handleTakeThread = async (threadId: string) => {
    setError(null);
    try {
      await api.takeThread(threadId);
      mutationSeqRef.current += 1;
      setTickets((prev) =>
        prev.map((t) => (t.thread_id === threadId ? { ...t, thread_state: "HUMAN_LOCKED" } : t)),
      );
      showNotice(`Hilo ${threadId} tomado (HUMAN_LOCKED).`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Error al tomar el hilo.");
    }
  };

  const handleReleaseThread = async (threadId: string) => {
    setError(null);
    try {
      await api.releaseThread(threadId);
      mutationSeqRef.current += 1;
      setTickets((prev) =>
        prev.map((t) => (t.thread_id === threadId ? { ...t, thread_state: "AUTO_ACTIVE" } : t)),
      );
      showNotice(`Hilo ${threadId} devuelto al bot (AUTO_ACTIVE).`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Error al devolver el hilo.");
    }
  };

  const handleSaveEdition = async (ticket: HandoffTicket, editedText: string) => {
    setError(null);
    try {
      const created = await api.saveEditionToCuration({
        ticket_id: ticket.ticket_id,
        thread_id: ticket.thread_id,
        program_id: ticket.program_id,
        question: ticket.lead_messages.join(" / ") || `Consulta ${ticket.program_id ?? ""}`.trim(),
        original_draft: ticket.draft_reply,
        proposed_answer: editedText,
      });
      mutationSeqRef.current += 1;
      setCurationItems((prev) => [created, ...prev]);
      showNotice("Edición guardada en curation_queue como PENDING.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Error al guardar la edición.");
    }
  };

  const handleApprove = async (itemId: string) => {
    setError(null);
    try {
      const { faq } = await api.approveCurationItem(itemId);
      mutationSeqRef.current += 1;
      setCurationItems((prev) => prev.filter((item) => item.item_id !== itemId));
      setFaqs((prev) => [faq, ...prev]);
      showNotice("Ítem aprobado y movido a FAQs aprobadas.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Error al aprobar el ítem.");
    }
  };

  const handleReject = async (itemId: string) => {
    setError(null);
    try {
      await api.rejectCurationItem(itemId);
      mutationSeqRef.current += 1;
      setCurationItems((prev) => prev.filter((item) => item.item_id !== itemId));
      showNotice("Ítem rechazado.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Error al rechazar el ítem.");
    }
  };

  return (
    <div className="min-h-screen bg-background">
      <header className="border-b bg-card">
        <div className="mx-auto max-w-6xl px-4 sm:px-6 h-14 flex items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <span className="text-sm font-semibold tracking-tight">UBE Copilot · HITL</span>
            <Badge variant="outline" className="hidden sm:inline-flex font-mono text-[11px]">
              {api.baseUrl}
            </Badge>
          </div>
          <div className="flex items-center gap-3">
            <PollingStatus
              lastUpdatedAt={lastUpdatedAt}
              isTabVisible={isTabVisible}
              hasError={error !== null}
            />
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => void loadAll({ manual: true })}
              disabled={loading || isRefreshing}
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading || isRefreshing ? "animate-spin" : ""}`} />
              Refrescar
            </Button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-6xl px-4 sm:px-6 py-6 space-y-4">
        {error && (
          <Alert variant="destructive" className="justify-between">
            <div className="flex items-start gap-2">
              <AlertCircle className="h-4 w-4 mt-0.5 shrink-0" />
              <span>{error}</span>
            </div>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => void loadAll({ manual: true })}
            >
              Reintentar
            </Button>
          </Alert>
        )}

        {notice && (
          <Alert variant="success">
            <CheckCircle2 className="h-4 w-4 mt-0.5 shrink-0" />
            <span>{notice}</span>
          </Alert>
        )}

        <Tabs defaultValue="tickets" className="w-full">
          <TabsList>
            <TabsTrigger value="tickets">
              Tickets de relevo
              <Badge variant="secondary" className="ml-1 px-1.5 py-0 text-[11px]">
                {tickets.length}
              </Badge>
            </TabsTrigger>
            <TabsTrigger value="curation">
              Cola de curación
              <Badge variant={curationItems.length > 0 ? "warning" : "secondary"} className="ml-1 px-1.5 py-0 text-[11px]">
                {curationItems.length}
              </Badge>
            </TabsTrigger>
          </TabsList>

          <TabsContent value="tickets">
            <TicketsTab
              tickets={tickets}
              loading={loading}
              onTakeThread={handleTakeThread}
              onReleaseThread={handleReleaseThread}
              onSaveEdition={handleSaveEdition}
            />
          </TabsContent>

          <TabsContent value="curation">
            <CurationTab
              items={curationItems}
              faqs={faqs}
              loading={loading}
              onApprove={handleApprove}
              onReject={handleReject}
            />
          </TabsContent>
        </Tabs>
      </main>
    </div>
  );
}

export default App;
