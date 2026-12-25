# Site check for the AWS move

**Date** 2026-12-25 · **Branch** `feature/claude-aws-frontend` (local only), on top of `feature/claude-aws-image`

Verdict: the site of `main` works behind a stand-in for CloudFront and S3 without a change. No commit touches
`frontend/`, so `SITE_BRANCH` in `infra/aws/archi.sh` stays as it is. Nothing found here stops the switch. Six points
need a person (table below), two of them before the switch.

Everything ran on one PC with made-up data and made-up OpenAI/Gemini answers.

## 1. Result

| Part | State | Detail |
|---|---|---|
| Build as `deploy_site` does it | works | 58 scripts, 31 styles, `index.html`, `favicon.svg`. API address is `/api/v1`; no old host, no local API address, no source map in the files. Lint 0 errors, 192 tests pass |
| Site and API on one address | works | every method the site uses is allowed; the longest wait in the site is below CloudFront's 120 s |
| Reload on a deep link, wrong address | works | all routes open after a full reload; an unknown address goes to `/discovery` |
| New response headers | works | nothing is blocked. There is no `Cross-Origin-Opener-Policy`, which the Google window needs |
| Sign-up, password sign-in, expired session | works | an old access token is renewed once; with both tokens invalid the site goes to `/login` |
| Google sign-in | works up to Google | the button opens Google's window with the site's own address as origin. The rest needs the console entry (below) |
| Taste start, search with streamed answer, swipe to 100 %, result | works | |
| Report and its picture | works | |
| Profile photo, picture upload of a work | works | the work goes straight from the browser to the store; the upload rule in `data.yaml` fits the request |
| Fixed in `frontend/` | nothing | |

| Needs a person | Who, when | Detail |
|---|---|---|
| Accounts that cannot come back | user, **before the switch** | Sign-ins are kept in the browser per address, so everybody signs in again. An account with neither a password nor Google (old guests, other social logins) has no way in. Count them with the query in section 4; if there are any, decide what to offer |
| Google console | user, **before the switch** | add the new address to the Authorized JavaScript origins early, it can take hours to work. Keep the old one |
| Old links | user, step 16 of `RUN.md` | Vercel's firewall redirect goes to one fixed address, so shared board links and profile QR codes would end on the first page. A project Routing Rule keeps the path (section 4). Open one old deep link after publishing it |
| Tabs left open on the old address | users, at the switch | they run the old code against a server that is gone; a reload helps |
| Later site updates | operator | a merge to `main` no longer updates the site, `deploy-site` does. Pull requests get no preview address. A new file in the site's root (`robots.txt` and the like) needs a change to `SitePaths` in `web.yaml` |
| Admin page | operator | server commit reads "unknown", and the services panel still lists the old providers |

Theme, language and chat drafts kept in the browser are lost with the old address. Boards come back from the server.

## 2. How it was tested

- Clean `git archive` export, `npm ci`, build with the variables of `deploy_site` and a dummy Google client ID.
- The image `archi-tinder-api:main-amd64`, PostgreSQL, Redis, an S3 stand-in and nginx. nginx follows `web.yaml` and
  `data.yaml`: path rule, headers, 403 for a missing file, no POST on the site, pictures on a second address, upload rule.
- Walk in a real browser at 390 and 1440 px, reading console and failed requests on each page: first page, sign-up, taste
  start, search, swipe, result, report, board, building, architect, profile, both uploads, people, competitions,
  settings, notifications, every route by reload, wrong addresses, expired sessions.
- Failed requests seen: 404 on `/personality/me/` (no test taken yet), 403 on `/people/` (account not verified with
  Google), 404 for the wrong IDs typed on purpose. The code gives the same answers in production.

## 3. What this does not prove

| Not covered | Covered instead by | Check on the day |
|---|---|---|
| Google sign-in to the end | the request the button makes | sign in once |
| CORS of the real S3 | same rule in nginx; upload address made by the image for the AWS endpoint, offline | upload one work |
| Pictures through the real CloudFront | second local address | upload one profile photo |
| https | the built files load nothing from an `http://` address; the server makes none on AWS settings (read in code) | look for "mixed content" in the console |
| Building pictures on other people's sites | a few hosts asked with a CloudFront `Referer`: same answer as without | swipe a few cards |
| Compression and caching of CloudFront | not tested | |

## 4. For the points above

Accounts without a way back (read-only, on `user_data`; tried on made-up data). A sign-in lasts 30 days after the last
visit, so of `cannot_return` only those who came within the last 30 days lose anything by the move:

```sql
select count(*) as all_accounts,
       count(*) filter (where u.password like '!%' or u.password = '') as no_password,
       count(*) filter (where (u.password like '!%' or u.password = '')
         and not exists (select 1 from accounts_socialaccount s
                         where s.user_id = p.id and s.provider = 'google')) as cannot_return
from accounts_userprofile p join auth_user u on u.id = p.user_id;
```

Redirect that keeps the path: in the old Vercel project, CDN >
[Routing Rules](https://vercel.com/docs/routing/project-routing-rules), path pattern `/:path*`, Redirect 307 to
`https://NEW-ADDRESS/:path*`, then **Publish**. It needs no deploy. Not tried here.

## 5. Faults production has today, not made worse, not fixed

- Mouse only: when text on the page is selected, the browser starts its own drag and the card stops following.
- A deep link opened in a new tab goes to `/login` and forgets where it was going.
- Opening `/result/:id` again asks for the report picture again. Cause not looked into.
- Seen once: a new account in the same tab started with the rest of the last account's first deck. In the code both
  sign-in and sign-out clear that deck; cause not looked into.

One small difference: when a style file is missing, Vercel answers with `index.html` and the page opens; S3 answers 403
and the site shows its error page. `deploy-site` puts the files of every build in the same `assets/` and deletes none, so this should not happen.

## 6. The seven small fixes on `develop`

They touch nine files (eight `.tsx`/`.ts`, one `.css`). **None of the nine exists on `main`**, which still has `.jsx`/`.js`.

| On `develop` | On `main` |
|---|---|
| `LoginPage`, `DiscoveryPage`, `PeopleDiscoveryPage`, `UserProfilePage`, `InboxView` (`.tsx`), `locales.ts` | same name, `.jsx` / `.js` |
| `boardReport/BoardReportParts.tsx`, `boardReport.module.css` | no such file; nearest is `BoardReportPage.jsx` with its `.module.css` |
| `PersonaReportPage.tsx` | no such file; nearest is `PersonaReport.jsx` |

So the seven commits cannot be picked as they are: each is a few lines to write again by hand, or they wait for the
deploy of `develop`. Whether `main` shows each of the seven faults was not compared.
