// Rising Tides Campaign API client. Node 18+, no dependencies.
//
//   RT_BASE_URL=https://... RT_API_KEY=... node rising_tides_client.mjs
//
// Prints every campaign and every post as one row per post.

export class RisingTides {
  constructor(baseUrl, apiKey) {
    this.baseUrl = baseUrl.replace(/\/+$/, "");
    this.apiKey = apiKey;
  }

  async request(method, path, body, headers = {}) {
    const response = await fetch(this.baseUrl + path, {
      method,
      headers: {
        Authorization: `Bearer ${this.apiKey}`,
        ...(body ? { "Content-Type": "application/json" } : {}),
        ...headers,
      },
      body: body ? JSON.stringify(body) : undefined,
    });
    const text = await response.text();
    let data;
    try {
      data = JSON.parse(text);
    } catch {
      data = { error: text.slice(0, 200) };
    }
    if (!response.ok) {
      throw new Error(`${method} ${path} failed: ${response.status} ${data.error ?? ""}`);
    }
    return data;
  }

  /** Every campaign on your account, with headline totals. */
  async listCampaigns() {
    return (await this.request("GET", "/api/v1/campaigns")).campaigns;
  }

  /** One campaign with totals and every post. */
  getCampaign(id) {
    return this.request("GET", `/api/v1/campaigns/${id}`);
  }

  /** One flat row per post across every tracked campaign. */
  async allPosts() {
    const rows = [];
    for (const campaign of await this.listCampaigns()) {
      if (!campaign.tracking) continue;
      const detail = await this.getCampaign(campaign.id);
      for (const post of detail.tracking?.posts ?? []) {
        rows.push({
          campaign_id: detail.id,
          artist: detail.artist,
          song: detail.song,
          fetched_at: detail.tracking.fetched_at,
          stale_since: detail.tracking.stale_since,
          ...post,
        });
      }
    }
    return rows;
  }
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const { RT_BASE_URL, RT_API_KEY } = process.env;
  if (!RT_BASE_URL || !RT_API_KEY) {
    console.error("Set RT_BASE_URL and RT_API_KEY first.");
    process.exit(1);
  }
  const client = new RisingTides(RT_BASE_URL, RT_API_KEY);
  for (const c of await client.listCampaigns()) {
    console.log(
      `${c.id}  ${c.status.padEnd(14)}  ${c.artist} - ${c.song}  posts=${c.tracking?.post_count ?? 0}  views=${c.tracking?.total_views ?? 0}`,
    );
  }
  for (const row of await client.allPosts()) console.log(JSON.stringify(row));
}
