import { useRemovedPosts, useRestoreRemovedPost } from "@/lib/queries"
import { Button } from "@/components/ui/button"
import type { RemovedPost } from "@/lib/types"

// The account when the link names one, else the post id.
function postLabel(post: RemovedPost): string {
  const handle = post.url.match(/\/@([^/?#]+)/)?.[1]
  return handle ? `@${handle}` : post.post_id
}

// Posts taken out of this campaign's tracker. They stay out until restored here.
export function RemovedPostsSection({ slug }: { slug: string }) {
  const { data, isLoading, isError, error } = useRemovedPosts(slug)
  const restore = useRestoreRemovedPost(slug)
  const removed = data?.removed ?? []

  return (
    <section className="rounded-[10px] bg-rt-bg-card border border-white/8 p-4 space-y-2">
      <h2 className="text-sm font-semibold text-rt-fg">Removed posts</h2>
      {isLoading && <p className="text-sm text-rt-fg-tertiary">Loading removed posts...</p>}
      {isError && (
        <p role="alert" className="text-sm text-red-600">
          {error?.message || "Failed to load removed posts"}
        </p>
      )}
      {restore.isError && (
        <p role="alert" className="text-sm text-red-600">
          {restore.error?.message || "Failed to restore the post"}
        </p>
      )}
      {!isLoading && !isError && removed.length === 0 && (
        <p className="text-sm text-rt-fg-tertiary">No posts have been removed from this campaign.</p>
      )}
      {removed.length > 0 && (
        <ul className="divide-y divide-white/5">
          {removed.map((post) => {
            const label = postLabel(post)
            return (
              <li key={post.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-2 text-sm">
                {/^https?:\/\//i.test(post.url) ? (
                  <a
                    href={post.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="text-rt-magenta hover:underline font-medium"
                  >
                    {label}
                  </a>
                ) : (
                  <span className="font-medium">{label}</span>
                )}
                <span className="text-rt-fg-tertiary capitalize">{post.platform}</span>
                <span className="text-rt-fg-tertiary">
                  Removed {new Date(post.removed_at).toLocaleDateString()}
                </span>
                <span className="text-rt-fg-tertiary min-w-0 flex-1 truncate">
                  {[post.removed_by, post.reason].filter(Boolean).join(" · ")}
                </span>
                <Button
                  variant="outline"
                  size="sm"
                  aria-label={`Restore ${label} (${post.platform} post ${post.post_id})`}
                  disabled={restore.isPending}
                  onClick={() => restore.mutate(post.id)}
                >
                  {restore.isPending && restore.variables === post.id ? "Restoring..." : "Restore"}
                </Button>
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}
