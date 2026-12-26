import { useState, type FormEvent } from "react";
import { KeyRound } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

interface ApiKeyFormProps {
  rejected: boolean;
  onSubmit: (key: string) => void;
}

export function ApiKeyForm({ rejected, onSubmit }: ApiKeyFormProps) {
  const [value, setValue] = useState("");

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    const key = value.trim();
    if (key) onSubmit(key);
  };

  return (
    <div className="min-h-screen bg-background flex items-center justify-center p-4">
      <Card className="w-full max-w-sm">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <KeyRound className="h-4 w-4" />
            UBE Copilot · HITL
          </CardTitle>
          <CardDescription>Ingresa la API key de gestión para abrir la consola.</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={handleSubmit} className="space-y-3">
            <label htmlFor="api-key" className="text-xs font-medium">
              API key
            </label>
            <input
              id="api-key"
              type="password"
              autoComplete="off"
              autoFocus
              value={value}
              onChange={(event) => setValue(event.target.value)}
              className="flex h-9 w-full rounded-md border border-input bg-card px-3 text-sm shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            />
            {rejected && (
              <p role="alert" className="text-xs text-rose-700">
                La API key no es válida. Revísala e inténtalo de nuevo.
              </p>
            )}
            <Button type="submit" className="w-full" disabled={!value.trim()}>
              Entrar
            </Button>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}
