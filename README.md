# AutoMatch 360 catalogue service

Run this directory as the root of the separate, public catalogue repository. Its default branch is main. The Android source, signing material and garage data belong outside this repository. The mobile app reads only public/catalogue.json through GitHub’s HTTPS raw-file endpoint. Images in the starter collection are packaged separately with the APK.

## Automatic updates

The workflow checks once per day at 06:17 UTC. It also runs on first push and on changes to approved proposals, and can be run manually in Actions. An unchanged upstream feed retains the same catalogue revision and news but advances the last verified check time. The importer retries transient errors twice per download and checks the official unzipped CSV if the archive is unavailable or fails validation. If both downloads fail, the run reports the failure and the last published snapshot stays available with its previous check time. Each source-supported change updates the same stable catalogue ID, and the workflow commits the snapshot and ID ledger together.

The starter feed is the official [FuelEconomy.gov vehicle bulk download](https://www.fueleconomy.gov/feg/download.shtml). This importer checks model year 2026 and later for Ford, Honda, Hyundai, Mazda, Toyota and Volkswagen sold in the United States. Entries are EPA ratings configurations. They can document powertrain, transmission, drive and ratings class while retail equipment and production or sales dates remain unknown. The source permits reuse of data with its requested credit. [Reuse terms](https://www.fueleconomy.gov/feg/disclaimer.shtml)

The feed is free and requires no key. Standard GitHub-hosted Actions runners for public repositories are free. This deployment uses the raw file endpoint. GitHub can disable scheduled workflows after 60 days of inactivity on a public repository. The daily run normally commits its successful check timestamp. [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions) · [Scheduled workflow rules](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

## Owner review

1. In Actions, open the most recent successful run and download **catalogue-review**. The job summary shows its check time, revision and issue count. The app displays the last source check in **Data sources**.
2. For a classic, announcement or manually researched correction, add a proposal to **proposals.json**. Set its decision to pending while it is under review. Use approved once the exact facts and sources are approved, or rejected to close it. Review editorial changes through a pull request. The fields are id, decision, summary, optional sourceDate, and version in the published version format. For a correction, retain the existing version ID. Optional epaIds links a precisely identified, same-market EPA configuration to a curated record. Retain the already published ID if an EPA version exists.
3. For a disputed field, add a record to **resolutions.json** after checking the underlying sources. Include id, field, claims with the unique current candidate values, value with the confirmed candidate or JSON null, and source with the citation for your decision. A resolution applies to that exact set of claims. A new disagreement goes back to review.
4. Run **Update verified catalogue** to check immediately. The app downloads the new snapshot when opened online.

Proposals and workflow artifacts in the separate public repository are public. Include only public vehicle facts, citations and audit details. Draft private notes elsewhere. Keep credentials, number plates, VINs, owner identities and personal garage records outside this repository.
