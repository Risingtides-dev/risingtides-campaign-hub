import { useEffect, useState, type FormEvent } from "react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"

// Only same-site paths, so a crafted ?next= can't send someone elsewhere.
function nextPath(): string {
  const next = new URLSearchParams(window.location.search).get("next") || "/"
  return next.startsWith("/") && !next.startsWith("//") && !next.startsWith("/login") ? next : "/"
}

export default function Login() {
  const [email, setEmail] = useState("")
  const [password, setPassword] = useState("")
  const [error, setError] = useState("")
  const [loading, setLoading] = useState(false)

  // Already signed in (or sign-in is off): go straight through.
  useEffect(() => {
    fetch("/api/auth/session")
      .then((res) => (res.ok ? res.json() : null))
      .then((session: { enabled: boolean; email: string | null } | null) => {
        if (session && (!session.enabled || session.email)) window.location.replace(nextPath())
      })
      .catch(() => {})
  }, [])

  async function handleSubmit(e: FormEvent) {
    e.preventDefault()
    setError("")
    setLoading(true)
    try {
      const res = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, password }),
      })
      if (res.ok) {
        window.location.replace(nextPath())
        return
      }
      const data = (await res.json().catch(() => ({}))) as { error?: string }
      setError(data.error || "Sign in failed.")
    } catch {
      setError("Network error. Try again.")
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="min-h-screen flex items-center justify-center bg-rt-bg-black px-4">
      <div className="w-full max-w-sm rounded-xl bg-rt-bg-card border border-white/8 p-6">
        <p className="text-center text-[11px] font-semibold uppercase tracking-[0.18em] text-rt-fg-tertiary">
          Rising Tides
        </p>
        <h1 className="mt-1 text-center text-xl font-bold font-display rt-gradient-text">Campaign Hub</h1>
        <form onSubmit={handleSubmit} className="mt-6 space-y-3">
          <Input
            type="email"
            autoComplete="email"
            placeholder="you@risingtidesent.com"
            aria-label="Email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
            autoFocus
          />
          <Input
            type="password"
            autoComplete="current-password"
            placeholder="Team password"
            aria-label="Team password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
          {error && (
            <p className="text-sm text-rt-magenta" role="alert">
              {error}
            </p>
          )}
          <Button type="submit" className="w-full" disabled={loading}>
            {loading ? "Signing in…" : "Sign in"}
          </Button>
        </form>
      </div>
    </div>
  )
}
