import { useEffect, useState } from "react"
import { api, type OfferState } from "@/lib/api"
import type { Creator } from "@/lib/types"
import { Button } from "@/components/ui/button"
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog"

type Props = {
  slug: string
  creator: Pick<Creator, "username" | "platform" | "posts_owed" | "total_rate">
  onClose: () => void
}

const labels = {
  none: "New offer", pending: "Awaiting acceptance", accepted: "Accepted",
  changed: "Booking changed", revoked: "Revoked", expired: "Expired",
}

export function OfferDialog({ slug, creator, onClose }: Props) {
  const [result, setResult] = useState<OfferState>()
  const [assets, setAssets] = useState("")
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState("")
  const [error, setError] = useState("")

  useEffect(() => {
    let active = true
    api.ugcOffer(slug, creator, "status").then(data => {
      if (!active) return
      setResult(data)
      setAssets(data.offer?.assets.join("\n") || "")
    }).catch(() => { if (active) setError("Could not load offer") })
    return () => { active = false }
  }, [slug, creator])

  async function update(action: "issue" | "revoke") {
    setBusy(true)
    setError("")
    setFeedback("")
    try {
      const links = assets.split("\n").map(line => line.trim()).filter(Boolean)
      setResult(await api.ugcOffer(slug, creator, action, links, result?.offer?.revision))
    } catch (e) {
      // A lost response may already have rotated the link. Reopen to check.
      setResult(undefined)
      setError(e instanceof Error ? e.message : "Could not confirm the offer")
    } finally {
      setBusy(false)
    }
  }

  async function copy(url: string) {
    try {
      await navigator.clipboard.writeText(url)
      setFeedback("Copied")
    } catch {
      setFeedback("Copy unavailable")
    }
  }

  const frozen = result?.state === "accepted" || result?.url ? result.offer : undefined
  const count = frozen?.posts_owed ?? creator.posts_owed
  const rate = frozen ? frozen.amount_cents / 100 : creator.total_rate
  const handle = creator.username.replace(/^@/, "")
  return (
    <Dialog open onOpenChange={open => { if (!open && !busy) onClose() }}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>@{handle} · {creator.platform === "instagram" ? "Instagram" : "TikTok"}</DialogTitle>
          <DialogDescription>
            {count} {count === 1 ? "post" : "posts"} · ${rate.toFixed(2)} total
          </DialogDescription>
        </DialogHeader>
        {error && <p role="alert">{error}</p>}
        {result && <>
          <p role="status">{labels[result.state]}</p>
          {result.url ? (
            <input aria-label="Private campaign link" readOnly value={result.url}
              onFocus={e => e.target.select()} className="w-full p-2 rounded border text-sm" />
          ) : result.state !== "accepted" && (
            <textarea aria-label="Asset links" rows={2} value={assets} disabled={busy}
              onChange={e => setAssets(e.target.value)} className="w-full p-2 rounded border text-sm"
              placeholder="Optional asset links, one per line" />
          )}
          {result.state !== "accepted" && <DialogFooter>
            {result.state === "pending" && (
              <Button disabled={busy} variant="outline" onClick={() => update("revoke")}>Revoke</Button>
            )}
            {result.url ? (
              <Button onClick={() => copy(result.url!)} disabled={busy}>{feedback || "Copy link"}</Button>
            ) : (
              <Button onClick={() => update("issue")} disabled={busy}>
                {result.state === "pending" ? "Replace link" : "Create link"}
              </Button>
            )}
          </DialogFooter>}
        </>}
      </DialogContent>
    </Dialog>
  )
}
