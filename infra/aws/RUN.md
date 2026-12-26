# Run sheet: ArchiTinder on AWS

One command per step, in `infra/aws/`: from Git Bash on Windows, from Terminal on a Mac ([section 7](#7-from-a-mac)). Every command may be given again: it goes on where the last one stopped.
A line that begins with `STOPPED` says what to do. The plan behind this is in
[docs/research/2026-12-aws-move](../../docs/research/2026-12-aws-move/); what each file does is at the top of the file.

**Three separate decisions of the user.** Part 1 touches nothing that is live. Part 2 reads the live Neon and R2. Part 3 is the switch.
Each needs its own yes.

"min" is waiting time: AWS's own figure where one is linked, otherwise an estimate that only a real account can confirm.

## 1. The new side, with empty databases

Needs: `aws login --profile archi` as the IAM user (a session lasts at most 12 hours; a command that finds it over says so and can be
given again), Docker Desktop running, npm. The API and the site are built from `origin/main`, or from a commit named on the command line.

| # | Command | Good when it ends with | min |
|---|---|---|---|
| 1 | `./archi.sh check` | `Nothing stands in the way`. Otherwise the lines marked `FIX`: [section 6](#6-what-a-new-account-may-refuse) | 1 |
| 2 | `./archi.sh up all` | the site's address and `complete` for all four stacks | 30 to 45 |

- Step 2 first asks for the e-mail address of the spending alarm and the amount in US dollars a month. Both go to AWS only.
  Without a keyboard: `./archi.sh up all <<<$'ADDRESS\nAMOUNT'`.
- It makes the network, then the database (10 to 15 min) beside the server, the image upload and CloudFront
  ([VPC origin: up to 15 min](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-vpc-origins.html)),
  then both databases with their logins and no tables, the API and the site. It does not contact Neon, R2, Railway or Vercel.
- `archi/railway-env` may be missing. The API then starts with a random `DJANGO_SECRET_KEY` and names what is missing, and the site is
  built without Google sign-in. Until part 2 the site opens, but nothing that needs data works: there are no tables.
- `up all` is `up network`, `up data`, `up server`, `up web`, `server databases`, `deploy-api`, `deploy-site`. Each can be given alone.

**Undo:** `./archi.sh down web`, `down server`, `down data`, `down network`, in this order. Each asks for a typed sentence.
CloudFront takes the longest (up to 30 min). If `down network` is refused because of a group or an address that is still in use, wait
15 minutes for CloudFront to let go and give it again.

**The user, meanwhile:** the secret `archi/railway-env`, and the site's address in the Google console (Authorized JavaScript origins).
`down web` and a new `up web` give another address: the Google console and the redirect must follow.

## 2. Copying the live data, as a trial

Reads Neon and R2. People can go on using the old site. Before step 4, the user has run [neon-reader.sql](neon-reader.sql) and pasted
both secrets. Or, as the user chose on 2026-12-26, the secret `archi/neon-owner` stands in for `archi/neon-reader`: the copy then signs in as
`neondb_owner`, in read-only sessions.

| # | Command | Good when it ends with | min |
|---|---|---|---|
| 3 | `./archi.sh server secrets` | `Neon is read as ...: its password is there`. It names what is missing. If it speaks of **two Neon servers**: the SQL runs on both, and the second password goes into `archi/neon-reader-buildings` | 1 |
| 4 | `./archi.sh server reader` | two lines `ok: archi_move_reader reads all ...` | 1 |
| 5 | `./archi.sh server pictures-where` | the only addresses are our own, other sites such as Google, and `none`. **`/media` or the Railway address means photos on Railway's own disk: stop, nothing here copies those** | 1 |
| 6 | `./archi.sh server buildings` | `archi_data: copied, every row the same` | 10 to 30 |
| 7 | `./archi.sh server people` | `user_data: copied, every row the same; photos copied` | 5 |
| 8 | `./archi.sh deploy-api` | `healthy`, and nothing listed as missing | 3 |
| 9 | `./archi.sh deploy-site` | `now shows releases/...`, without a `NOTE` about Google sign-in | 3 |

Then try the site: sign-in, search, swipe, report picture, photo upload. What is written there now is **thrown away** by step 11.
From step 6 on `down` needs a longer sentence, and the database cannot be deleted by accident (`./archi.sh protect`, done automatically).

**Undo:** nothing on Neon, R2 or Railway has changed.

## 3. The switch

Agree on the time first. Merges to `main`, migrations and Make DB loads are stopped until part 3 is accepted.

| # | Who | What | Good when | min |
|---|---|---|---|---|
| 10 | operator | `./archi.sh server buildings` | `every row the same` | 10 to 30 |
| 11 | user, Railway | service `archi-tinder` > Deployments > the active one > **Remove**. **The site is down from here** | the old address no longer answers `/api/v1/meta/roles/` | 1 |
| 12 | operator | `./archi.sh server people` | `every row the same; photos copied. The API is stopped` | 5 |
| 13 | operator | `./archi.sh server open` | `both databases are live`. It refuses when a needed value is missing, or when the API runs with older settings: then steps 8, 12, 13 | 1 |
| 14 | operator | `./archi.sh server start` | `healthy` | 1 |
| 15 | user | try the new address: Google sign-in, search, swipe, report picture, profile photo, upload of a work | all six work | 5 |
| 16 | user, Vercel | project > CDN > [Routing Rules](https://vercel.com/docs/routing/project-routing-rules) > rule `move-to-aws`: path pattern `/:path*`, Redirect 307 to `NEW-ADDRESS/:path*` > **Publish**. It can be saved and tried with Test Rules the day before. Not the Firewall redirect: that one sends every old link to the first page | an old `/user/ID` link opens the same page on the new address. **The site is up again** | 2 |
| 17 | operator, 10 minutes after step 11 | `./archi.sh server photos` | `verify` finds no difference. Upload permits that Railway gave out just before it stopped are over by then | 2 |

People have to sign in again: the browser keeps sign-ins per address. Railway, Neon, R2 and Vercel are closed as soon as the new site is accepted, with no waiting period (user, 2026-12-26). First take a final copy of both Neon databases and the photos to S3; each closing needs its own yes. Closing Neon also ends the development branches, so developers need another database first. Cloudflare keeps the domain and stays.

## 4. Way back

**Before step 16**, or as long as nothing written on AWS needs to be kept:

1. User, Vercel: delete the rule `move-to-aws` > Publish (if it was made).
2. User, Railway: Deployments > three dots on the removed one > **Rollback**. It brings back the same image with its variables, but
   [only within 72 hours](https://docs.railway.com/pricing/plans#image-retention-policy) of step 11 (Hobby plan). Later only
   **Redeploy** is left: it builds again, with the newest version of every package, so try the site before sending people there.
3. `./archi.sh server stop`, then `./archi.sh server release` (type `release`). The next try begins at step 10.

**After step 16**, keeping what people wrote on AWS. Two standstills, so agree beforehand until when problems are solved on AWS instead.

| # | Who | What | Good when |
|---|---|---|---|
| 1 | user, AWS | secret `archi/neon-owner`: the password of `neondb_owner` (with two Neon servers also `archi/neon-owner-buildings`) | in the list |
| 2 | operator | `./archi.sh server back-buildings`. People can go on | `RESULT: the same` |
| 3 | operator | `./archi.sh server back-people`. **The site is down from here** | `Neon has everything in user_data_back and archi_data_back` |
| 4 | user, Railway | Variables: `DB_NAME` = `user_data_back`, `BUILDINGS_DB_NAME` = `archi_data_back`. Empty the Redis (`redis-cli flushall`), then Redeploy. This builds again with the newest version of every package: try the site before step 5 | the old address answers `/api/v1/meta/roles/` |
| 5 | user, Vercel | delete the rule `move-to-aws` > Publish | the old address shows the old site |

Make DB then loads into `archi_data_back`. **Switching a second time after this is not covered here**: the newest data is in the two
`_back` databases, and copying the old ones would lose it. See
[cutover-checklist.md](../../docs/research/2026-12-aws-move/cutover-checklist.md#switching-again-after-a-way-back).

## 5. Later

| When | Command |
|---|---|
| A release: migrations, API, site | [docs/runbooks/deploy.md](../../docs/runbooks/deploy.md) |
| The API does not start after `deploy-api` | nothing: the previous one runs again by itself |
| It is healthy but wrong | `./archi.sh deploy-api back` |
| The last site again | `./archi.sh deploy-site back` |
| A changed secret | `./archi.sh deploy-api`: settings are read when the container is made |
| What is going on | `./archi.sh status`, `./archi.sh server log` |
| The server hangs | EC2 console > `archi` > Reboot. API and Redis start by themselves |
| After the move: no long-lived key | `archi/app-bucket-key` belongs to a login that may use the two photo buckets only. Let the API use the server's own role instead, then delete that login and the secret |

What runs on the server is the last **commit** on this PC, not the files as they are.

## 6. What a new account may refuse

`check` asks these first, in this order.

| What | How `check` sees it | What to do |
|---|---|---|
| [CloudFront wants the account verified](https://repost.aws/knowledge-center/cloudfront-distribution-errors) | makes a real, switched-off distribution | the Support case it prints, at once: people report 2 to 6 days. Everything except `up web` works meanwhile |
| [CloudFront waits less than 120 s for the API](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/cloudfront-limits.html) | the same distribution asks for 120 s | raise the quota "Response timeout per origin", in us-east-1 |
| [The free plan](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html) refuses services and sizes | reads the plan | upgrade the plan |
| [The simple kind of sign-up](https://docs.aws.amazon.com/accounts/latest/reference/manage-acct-creating.html): fixed region, fewer services | the account belongs to someone else's organization, or IAM is refused | a new account from "Sign up for AWS (advanced)" |
| Services answer only [after activation](https://repost.aws/knowledge-center/create-and-activate-aws-account), up to 24 hours | one question to each | wait for the mail |
| [vCPU quota](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-resource-limits.html), "Running On-Demand Standard instances": 2 needed | reads the quota | the command it prints |
| [PostgreSQL 17.12](https://docs.aws.amazon.com/AmazonRDS/latest/PostgreSQLReleaseNotes/postgresql-versions.html) on db.t4g.small | asks whether it can be ordered | the command it prints lists what can |
| [VPC origin](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-vpc-origins.html) to a server with a public address | **cannot be seen before `up web`** | the fallback below |

**Fallback, a server without a public address:** `./archi.sh down web`, `./archi.sh down server`, `./archi.sh up network nat`, then
`./archi.sh up all`. The NAT gateway costs extra every month. The databases stay; the server and the site's address are new.

## 7. From a Mac

`archi.sh` needs nothing from Homebrew. These have to be there: git (`xcode-select --install`), Docker Desktop, running, Node.js 22 with npm,
and a current AWS CLI 2, one that knows `aws login`. `raw_upload.py`, which no release needs, also wants [uv](https://docs.astral.sh/uv/).

Once per Mac, and the second line again when a session is over:

```bash
aws configure set region ap-northeast-2 --profile archi
aws login --profile archi                       # as the IAM user archi-admin, in the browser
mkdir -p ~/.archi-aws
aws sts get-caller-identity --profile archi --query Account --output text | sed 's/$/ ap-northeast-2/' >~/.archi-aws/account
./archi.sh status
```

`~/.archi-aws/account` holds the account number and the region. `archi.sh` refuses every other account, so make the file only while signed
in to ours, and never commit it. `./archi.sh check` makes it too, but **`check` is not read-only**: when it has no trial noted in
`~/.archi-aws/probe`, it makes a switched-off CloudFront distribution, which the next `check` deletes.
