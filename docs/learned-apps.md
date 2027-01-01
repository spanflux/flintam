# Apps FlintAM has learned

Real apps we ran FlintAM on, each on our own test copy. FlintAM tried their API calls, watched what changed and wrote down the rules it found. We then checked by hand whatever looked like a bug. Where FlintAM ran more than once, the calls are added up.

| App | Calls tried | Named by | What came of it |
|---|---|---|---|
| [Spree](https://github.com/spree/spree) 6.1.1 | 9,000 | us | Removing store credit from an order with a gift card on it loses the gift card's money. We noticed it reading FlintAM's rules; FlintAM didn't flag it. [Reported](https://github.com/spree/spree/issues/15731); fixed in Spree's newer code. [Read the story](https://flintam.com/learned/) |
| [Invoice Ninja](https://github.com/invoiceninja/invoiceninja) 5.14.1 | 12,000 | us | A deleted payment can still be refunded through the API, and the customer's paid total goes below zero. FlintAM flagged it. [Reported](https://github.com/invoiceninja/invoiceninja/issues/13628); fixed in Invoice Ninja 5.14.2 |
| [Snipe-IT](https://github.com/grokability/snipe-it) 8.8.7 | 4,102 | us | A component can't be edited once its quantity is 0 ([reported](https://github.com/grokability/snipe-it/issues/20334); fixed in Snipe-IT's newer code), and a license seat can't move from an asset to a person through the API ([reported](https://github.com/grokability/snipe-it/issues/20335); fixed in Snipe-IT's newer code). We noticed both reading FlintAM's rules; FlintAM didn't flag them. [Read the story](https://flintam.com/learned/) |
| [InvoiceShelf](https://github.com/InvoiceShelf/InvoiceShelf) 2.4.9 | 10,946 | us | An API payment larger than the amount due is saved, but the invoice stays unpaid. We noticed it reading FlintAM's rules; FlintAM didn't flag it. [Reported](https://github.com/InvoiceShelf/InvoiceShelf/issues/1052) |
| [Documenso](https://github.com/documenso/documenso) 2.23.1 | 6,618 | us | Sending a document that isn't ready through the API answers with a server error. FlintAM flagged it. [Reported](https://github.com/documenso/documenso/issues/3717). A document also stays pending after its last unsigned person is removed. We found that one reading Documenso's code, then taught FlintAM to try steps in both orders, and it now finds it by itself. [Reported](https://github.com/documenso/documenso/issues/3716) |
| [Gitea](https://github.com/go-gitea/gitea) 28.5.0 | 2,500 | us | A crash when an issue depends on itself, in a circle, or twice. [Reported](https://github.com/go-gitea/gitea/issues/41012); already fixed in Gitea's newer code. [Read what it learned](https://flintam.com/learned/gitea/) |
| [listmonk](https://github.com/knadh/listmonk) 6.2.0 | 1,323 | us | Making the wrong kind of template the default leaves no default. We noticed it reading FlintAM's rules; FlintAM didn't flag it. [Reported](https://github.com/knadh/listmonk/issues/3440); fixed in listmonk's newer code. [Read what it learned](https://flintam.com/learned/listmonk/) |
| [Akaunting](https://github.com/akaunting/akaunting) 3.3.3 | 4,500 | us | FlintAM flagged nothing that was a bug. It learned accounts and transfers, not invoices |
| [Lago](https://github.com/getlago/lago) 1.59.0 | 12,000 | us | Nothing new to report. FlintAM first missed [a bug someone else had already reported](https://github.com/getlago/lago-api/issues/7634); since 0.1.9 it finds it. It didn't learn recording payments or credit notes, which need a paid license |
| [ezBookkeeping](https://github.com/mayswind/ezbookkeeping) 2.2.0 | 12,000 | us | Nothing to report. A few things looked like bugs, and by hand none was |
| [Vikunja](https://github.com/go-vikunja/vikunja) 2.9.1 | 1,461 | us | Nothing to report. A few rules looked like permission holes, and by hand every one was FlintAM's mistake |
| [Kimai](https://github.com/kimai/kimai) 2.76.0 | 2,472 | us | Nothing to report |
| [Redmine](https://github.com/redmine/redmine) 6 | 1,996 | us | Nothing to report |
| [Directus](https://github.com/directus/directus) 12.7.0 | 2,071 | us | Nothing worth reporting. The run stopped early, when Directus began limiting our calls |

FlintAM sometimes mixes up conditions, so a rule here is a lead to check, not a fact about the app. None of these projects is connected with FlintAM.

## Name the next one

[Name an app](https://github.com/spanflux/flintam/issues/new?template=name-an-app.yml), or add a 👍 to one already on [the wish list](https://github.com/spanflux/flintam/issues?q=is%3Aissue+is%3Aopen+label%3Aname-an-app+sort%3Areactions-%2B1-desc). It needs public code and a web API, and has to run in Docker.
