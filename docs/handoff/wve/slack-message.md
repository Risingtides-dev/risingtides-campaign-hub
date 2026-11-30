# Draft for #wve-rt-dev (edit before posting)

@carlson here is the package for pulling your campaign results from our side.

It is a read-only API scoped to WVE campaigns:

- `GET /api/v1/campaigns` lists every campaign we are running for you, with post count, total views and total likes.
- `GET /api/v1/campaigns/{id}` returns one campaign with every post: URL, platform, views, likes and upload date.

Auth is a bearer key. Numbers come from our live tracker and each response says how fresh they are.

Attached: the API guide, an OpenAPI spec, a Postman collection, and working examples in shell, Python and Node.

Base URL: https://api.risingtidesviral.com

I am DMing you the key now.

For the other direction (your posts into our tracker), can you send your read API docs and a key for us? We need a campaign identifier, the post URL and the post date at minimum.
