# Changelog

## 0.5.0 (2026-12-02)

### Features

- **Organisers see and manage team members** ([#37](https://github.com/MillionTechies/amt-community/pull/37))
  - Open a team from the console to see each member's card and email, and email the whole team
  - Make a member the team leader or remove them while the hackathon is open
  - A Participants page lists everyone registered, their team and email, with CSV export
  - Removals read "was removed from", and whoever made the change is no longer emailed about it

## 0.4.0 (2026-12-01)

### Features

- **Makechangelog** ([#33](https://github.com/MillionTechies/amt-community/pull/33))
  - Generate the integrations key in the Fernet format it needs
  - Write each release's changelog with scripts/makechangelog.py
  - Start CHANGELOG.md with release 0.3.0
- **Feat(hackathons): add team discovery and collaboration workspace** ([#35](https://github.com/MillionTechies/amt-community/pull/35))
  - feat(hackathons): add team discovery and collaboration workspace
  - test(hackathons): cover team collaboration branches

## 0.3.0 (2026-11-28)

### Features

- **Hackathon participation** ([#29](https://github.com/MillionTechies/amt-community/pull/29))
  - Register for hackathons before finding a team
  - Drop the backfill migration: join codes are set on save
- **Invitations** ([#30](https://github.com/MillionTechies/amt-community/pull/30))
  - Invite anyone by email: invite, sign up, accept
  - Regenerate the invitations migration on top of the single participation migration
- **Organisation positions** ([#31](https://github.com/MillionTechies/amt-community/pull/31))
  - Organisation positions that grant roles, and a public organisation page
