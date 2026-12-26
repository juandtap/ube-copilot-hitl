export type ReasonCategory = "LOW_CONFIDENCE" | "RULE_BLOCK" | "HIGH_INTENT" | "USER_REQUEST";

export type ThreadState = "AUTO_ACTIVE" | "HUMAN_LOCKED";

export interface HandoffTicket {
  ticket_id: string;
  thread_id: string;
  phone_normalized: string;
  program_id: string | null;
  program_name: string | null;
  modality: string | null;
  confidence_score: number | null;
  status: "draft" | "open" | "resolved";
  send_mode: "OFF" | "SHADOW" | "LIVE";
  reason: string;
  reason_category: ReasonCategory;
  thread_state: ThreadState;
  summary_3_lines: string[];
  draft_reply: string;
  lead_messages: string[];
  created_at: string;
}

export interface CurationItem {
  item_id: string;
  ticket_id: string | null;
  thread_id: string;
  program_id: string | null;
  question: string;
  original_draft: string;
  proposed_answer: string;
  status: "PENDING" | "APPROVED" | "REJECTED";
  created_at: string;
  reviewed_at: string | null;
  reviewer_notes: string | null;
}

export interface ApprovedFAQ {
  faq_id: string;
  curation_item_id: string;
  program_id: string | null;
  question: string;
  answer: string;
  approved_at: string;
}

const API_BASE_URL = (import.meta.env.VITE_API_URL ?? "http://localhost:8000").replace(/\/+$/, "");

const API_KEY_STORAGE = "ube-hitl-api-key";

// sessionStorage: la clave dura lo que la pestaña y nunca se incluye en el bundle.
export const apiKeyStore = {
  get: (): string => window.sessionStorage.getItem(API_KEY_STORAGE) ?? "",
  set: (key: string): void => window.sessionStorage.setItem(API_KEY_STORAGE, key),
  clear: (): void => window.sessionStorage.removeItem(API_KEY_STORAGE),
};

export class UnauthorizedError extends Error {}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      "X-API-Key": apiKeyStore.get(),
      ...(init?.headers ?? {}),
    },
  });

  if (!response.ok) {
    let detail = `Error HTTP ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: string };
      if (body.detail) detail = body.detail;
    } catch {
      // Mantener mensaje HTTP genérico si el cuerpo no es JSON.
    }
    if (response.status === 401) throw new UnauthorizedError(detail);
    throw new Error(detail);
  }

  return (await response.json()) as T;
}

export const api = {
  baseUrl: API_BASE_URL,

  async listOpenTickets(): Promise<HandoffTicket[]> {
    const data = await requestJson<{ count: number; tickets: HandoffTicket[] }>("/api/tickets");
    return data.tickets.filter((t) => t.status !== "resolved");
  },

  async takeThread(threadId: string): Promise<{ thread_id: string; state: ThreadState }> {
    return requestJson(`/api/threads/${encodeURIComponent(threadId)}/take`, { method: "POST" });
  },

  async releaseThread(threadId: string): Promise<{ thread_id: string; state: ThreadState }> {
    return requestJson(`/api/threads/${encodeURIComponent(threadId)}/release`, { method: "POST" });
  },

  async saveEditionToCuration(payload: {
    ticket_id: string;
    thread_id: string;
    program_id: string | null;
    question: string;
    original_draft: string;
    proposed_answer: string;
  }): Promise<CurationItem> {
    return requestJson<CurationItem>("/api/curation", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  async listPendingCuration(): Promise<CurationItem[]> {
    const data = await requestJson<{ count: number; items: CurationItem[] }>(
      "/api/curation?status=PENDING",
    );
    return data.items;
  },

  async approveCurationItem(itemId: string): Promise<{ item: CurationItem; faq: ApprovedFAQ }> {
    return requestJson(`/api/curation/${encodeURIComponent(itemId)}/approve`, {
      method: "POST",
      body: JSON.stringify({}),
    });
  },

  async rejectCurationItem(itemId: string): Promise<{ item: CurationItem }> {
    return requestJson(`/api/curation/${encodeURIComponent(itemId)}/reject`, {
      method: "POST",
      body: JSON.stringify({}),
    });
  },

  async listApprovedFaqs(): Promise<ApprovedFAQ[]> {
    const data = await requestJson<{ count: number; faqs: ApprovedFAQ[] }>("/api/faqs");
    return data.faqs;
  },
};
