import { describe, it, expect, vi, beforeEach } from "vitest"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { RemovedPostsSection } from "../RemovedPostsSection"

const mocks = vi.hoisted(() => ({
  list: { data: undefined as unknown, isLoading: false, isError: false, error: null as Error | null },
  restore: { mutate: vi.fn(), isPending: false, isError: false, error: null, variables: undefined },
}))
vi.mock("@/lib/queries", () => ({
  useRemovedPosts: () => mocks.list,
  useRestoreRemovedPost: () => mocks.restore,
}))

const post = {
  id: 7, platform: "tiktok", post_id: "7301", url: "https://www.tiktok.com/@creator/video/7301",
  removed_at: "2026-12-28T12:00:00Z", removed_by: "cobrand", reason: "taken off the tracker",
}

describe("RemovedPostsSection", () => {
  beforeEach(() => {
    mocks.list = { data: undefined, isLoading: false, isError: false, error: null }
    mocks.restore.mutate.mockClear()
  })

  it("says so when no posts have been removed", () => {
    mocks.list.data = { removed: [] }
    render(<RemovedPostsSection slug="song" />)
    expect(screen.getByText("No posts have been removed from this campaign.")).toBeInTheDocument()
  })

  it("lists a removed post and restores it by its row id", async () => {
    mocks.list.data = { removed: [post] }
    render(<RemovedPostsSection slug="song" />)
    expect(screen.getByRole("link", { name: "@creator" })).toHaveAttribute("href", post.url)
    await userEvent.setup().click(screen.getByRole("button", { name: "Restore @creator (tiktok post 7301)" }))
    expect(mocks.restore.mutate).toHaveBeenCalledWith(7)
  })

  it("does not turn a non-web address into a link", () => {
    mocks.list.data = { removed: [{ ...post, url: "javascript:alert(1)" }] }
    render(<RemovedPostsSection slug="song" />)
    expect(screen.queryByRole("link")).toBeNull()
    expect(screen.getByText("7301")).toBeInTheDocument()
  })

  it("shows a load failure instead of the empty line", () => {
    mocks.list = { data: undefined, isLoading: false, isError: true, error: new Error("boom") }
    render(<RemovedPostsSection slug="song" />)
    expect(screen.getByRole("alert")).toHaveTextContent("boom")
    expect(screen.queryByText("No posts have been removed from this campaign.")).toBeNull()
  })
})
