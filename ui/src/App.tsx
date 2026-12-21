import { useCallback, useEffect, useState } from "react";
import { AlertCircle, CheckCircle2, RefreshCw } from "lucide-react";
import { CurationTab } from "@/components/CurationTab";
import { TicketsTab } from "@/components/TicketsTab";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api, type ApprovedFAQ, type CurationItem, type HandoffTicket } from "@/lib/api";

export function App() {
  const [tickets, setTickets] = useState<HandoffTicket[]>([]);
  const [curationItems, setCurationItems] = useState<CurationItem[]>([]);
  const [faqs, setFaqs] = useState<ApprovedFAQ[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [openTickets, pendingItems, approvedFaqs] = await Promise.all([
        api.listOpenTickets(),
        api.listPendingCuration(),
        api.listApprovedFaqs(),
      ]);
      setTickets(openTickets);
      setCurationItems(pendingItems);
      setFaqs(approvedFaqs);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "No se pudo conectar con la API de FastAPI.",
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const showNotice = (message: string) => {
    setNotice(message);
    window.setTimeout(() => setNotice(null), 4000);
  };

  const handleTakeThread = async (threadId: string) => {
    setError(null);
    try {
      await api.takeThread(threadId);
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
          <Button type="button" variant="outline" size="sm" onClick={() => void loadAll()} disabled={loading}>
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            Actualizar
          </Button>
        </div>
      </header>

      <main className="mx-auto max-w-6xl px-4 sm:px-6 py-6 space-y-4">
        {error && (
          <Alert variant="destructive" className="justify-between">
            <div className="flex items-start gap-2">
              <AlertCircle className="h-4 w-4 mt-0.5 shrink-0" />
              <span>{error}</span>
            </div>
            <Button type="button" variant="ghost" size="sm" onClick={() => void loadAll()}>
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
