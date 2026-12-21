import { useState } from "react";
import { Check, CheckCircle2, ClipboardList, X } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import type { ApprovedFAQ, CurationItem } from "@/lib/api";

interface CurationTabProps {
  items: CurationItem[];
  faqs: ApprovedFAQ[];
  loading: boolean;
  onApprove: (itemId: string) => Promise<void>;
  onReject: (itemId: string) => Promise<void>;
}

export function CurationTab({ items, faqs, loading, onApprove, onReject }: CurationTabProps) {
  const [busyId, setBusyId] = useState<string | null>(null);

  const handleReview = async (itemId: string, action: () => Promise<void>) => {
    setBusyId(itemId);
    try {
      await action();
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="space-y-6">
      {loading && items.length === 0 ? (
        <Card>
          <CardContent className="py-12 text-center text-sm text-muted-foreground">
            Cargando cola de curación...
          </CardContent>
        </Card>
      ) : items.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col items-center justify-center py-12 text-center">
            <ClipboardList className="h-9 w-9 text-muted-foreground/60 mb-2" />
            <p className="text-sm font-medium">No hay ítems PENDING en curación</p>
            <p className="text-xs text-muted-foreground mt-1">
              Al guardar una edición desde Tickets de relevo aparecerá aquí para revisión.
            </p>
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-4">
          {items.map((item) => (
            <Card key={item.item_id}>
              <CardHeader className="pb-3">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <CardTitle className="text-sm font-semibold">{item.question}</CardTitle>
                    <CardDescription className="text-xs mt-1">
                      {item.thread_id}
                      {item.program_id ? ` · ${item.program_id}` : ""}
                    </CardDescription>
                  </div>
                  <Badge variant="warning">{item.status}</Badge>
                </div>
              </CardHeader>
              <CardContent className="space-y-4">
                {/* Vista comparativa simple */}
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  <div className="rounded-md border bg-muted/40 p-3">
                    <p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground mb-1.5">
                      Borrador IA
                    </p>
                    <p className="text-sm whitespace-pre-wrap">
                      {item.original_draft || "Sin borrador previo."}
                    </p>
                  </div>
                  <div className="rounded-md border border-emerald-200 bg-emerald-50/40 p-3">
                    <p className="text-[11px] font-semibold uppercase tracking-wide text-emerald-800 mb-1.5">
                      Texto enviado / propuesto
                    </p>
                    <p className="text-sm whitespace-pre-wrap">{item.proposed_answer}</p>
                  </div>
                </div>

                <div className="flex items-center justify-end gap-2">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={busyId !== null}
                    onClick={() => handleReview(item.item_id, () => onReject(item.item_id))}
                  >
                    <X className="h-4 w-4" />
                    Rechazar
                  </Button>
                  <Button
                    type="button"
                    variant="success"
                    size="sm"
                    disabled={busyId !== null}
                    onClick={() => handleReview(item.item_id, () => onApprove(item.item_id))}
                  >
                    <Check className="h-4 w-4" />
                    Aprobar
                  </Button>
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}

      {/* Resumen compacto de FAQs aprobadas */}
      <Card>
        <CardHeader className="pb-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <CheckCircle2 className="h-4 w-4 text-emerald-600" />
              <CardTitle className="text-sm">FAQs aprobadas</CardTitle>
            </div>
            <Badge variant="success">{faqs.length}</Badge>
          </div>
        </CardHeader>
        <CardContent>
          {faqs.length === 0 ? (
            <p className="text-xs text-muted-foreground">
              Aún no hay respuestas aprobadas. Los ítems aprobados pasan automáticamente aquí.
            </p>
          ) : (
            <div className="space-y-2.5">
              {faqs.map((faq) => (
                <div key={faq.faq_id} className="rounded-md border p-3 text-sm">
                  <p className="font-medium">{faq.question}</p>
                  <p className="text-muted-foreground mt-1 whitespace-pre-wrap">{faq.answer}</p>
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
