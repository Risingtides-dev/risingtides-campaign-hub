import { render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter, Route, Routes } from "react-router-dom"
import { expect, it, vi } from "vitest"
import CampaignOutreach from "./CampaignOutreach"

const { markSent } = vi.hoisted(() => ({
  markSent: vi.fn().mockResolvedValue({ ok: true, sent: ["alice"], errors: [] }),
}))

const campaign = { artist: "Artist", song: "Song" }
const template = "Hey {creator}, {artist} - {song}: ${rate} for {posts} posts"

vi.mock("@/lib/queries", () => ({
  useCampaign: () => ({ data: campaign }),
  useOutreach: () => ({
    data: {
      campaign,
      messages: [{ id: 1, username: "alice", rate_offered: 50, posts_offered: 2, status: "draft" }],
      network_creators: [],
      templates: { offer: template },
    },
  }),
  useOutreachStatus: () => ({}),
  useAddToOutreach: () => ({}),
  useRemoveFromOutreach: () => ({}),
  useConfirmOutreach: () => ({}),
  useMarkOutreachSent: () => ({ mutateAsync: markSent }),
}))

it("copies a personalized draft and records it only after confirmation", async () => {
  const user = userEvent.setup()
  const writeText = vi.spyOn(navigator.clipboard, "writeText")
  render(
    <MemoryRouter initialEntries={["/campaign/test/outreach"]}>
      <Routes>
        <Route path="/campaign/:slug/outreach" element={<CampaignOutreach />} />
      </Routes>
    </MemoryRouter>,
  )

  await user.click(screen.getByRole("button", { name: "Copy message" }))
  expect(writeText).toHaveBeenCalledWith("Hey alice, Artist - Song: $50 for 2 posts")
  await user.click(screen.getByRole("button", { name: "Mark as sent (1)" }))
  const dialog = screen.getByRole("dialog", { name: "Mark as sent" })
  expect(within(dialog).queryByText(/send it outside the Hub/)).not.toBeNull()
  expect(markSent).not.toHaveBeenCalled()

  await user.click(within(dialog).getByRole("button", { name: "Mark as sent" }))
  expect(markSent).toHaveBeenCalledTimes(1)
  expect(markSent).toHaveBeenCalledWith({
    usernames: ["alice"],
    message_template: template,
  })
  await screen.findByText("Marked sent: @alice")
})
