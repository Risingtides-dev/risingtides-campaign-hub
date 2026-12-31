import { expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { api } from "@/lib/api"
import { OfferDialog } from "../OfferDialog"

const creator = { username: "maya", platform: "instagram", posts_owed: 2, total_rate: 125 }
const offer = { revision: "r1", amount_cents: 12500, posts_owed: 2, assets: [] }
const url = "https://example.org/#/ugc/test"

it("issues only after a click, copies locally, and revokes the exact revision", async () => {
  const user = userEvent.setup()
  const copy = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue()
  const send = vi.spyOn(api, "ugcOffer")
    .mockResolvedValueOnce({ state: "none" })
    .mockResolvedValueOnce({ state: "pending", url, offer })
    .mockResolvedValueOnce({ state: "revoked", offer })
  render(<OfferDialog slug="song" creator={creator} onClose={() => {}} />)
  await user.type(await screen.findByLabelText("Asset links"), "https://example.org/pack")
  expect(send).toHaveBeenCalledTimes(1)
  await user.click(screen.getByRole("button", { name: "Create link" }))
  expect(send).toHaveBeenLastCalledWith("song", creator, "issue", ["https://example.org/pack"], undefined)
  await user.click(await screen.findByRole("button", { name: "Copy link" }))
  expect(copy).toHaveBeenCalledWith(url)
  await user.click(screen.getByRole("button", { name: "Revoke" }))
  expect(send).toHaveBeenLastCalledWith("song", creator, "revoke", ["https://example.org/pack"], "r1")
  expect(await screen.findByText("Revoked")).toBeInTheDocument()
  expect(screen.queryByDisplayValue(url)).toBeNull()
})

it("shows the accepted terms instead of the latest edited roster rate", async () => {
  vi.spyOn(api, "ugcOffer").mockResolvedValue({ state: "accepted", offer })
  render(<OfferDialog slug="song" creator={{ ...creator, total_rate: 999 }} onClose={() => {}} />)
  expect(await screen.findByText("Accepted")).toBeInTheDocument()
  expect(screen.getByText(/\$125.00 total/)).toBeInTheDocument()
  expect(screen.queryByText("Replace link")).toBeNull()
  expect(screen.queryByText("Revoke")).toBeNull()
})

it("preserves the URL on clipboard failure without issuing a second token", async () => {
  const user = userEvent.setup()
  vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("blocked"))
  const send = vi.spyOn(api, "ugcOffer").mockResolvedValueOnce({ state: "pending", offer })
    .mockResolvedValueOnce({ state: "pending", url, offer })
  render(<OfferDialog slug="song" creator={creator} onClose={() => {}} />)
  await user.click(await screen.findByText("Replace link"))
  await user.click(await screen.findByText("Copy link"))
  expect(await screen.findByText("Copy unavailable")).toBeInTheDocument()
  expect(screen.getByDisplayValue(url)).toBeInTheDocument()
  expect(send).toHaveBeenCalledTimes(2)
})
