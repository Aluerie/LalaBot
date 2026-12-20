# 📚 LalaBot's docs

Start with the repo's [README](../README.md): what LalaBot does, every command and every alert, in a page.
Then pick by what you want to know:

| Page | Read it to learn | Length |
| --- | --- | --- |
| 🩺 [how-it-works.md](how-it-works.md) | The whole system: how the four bots are kept up, what notices when something breaks, every notification and where it comes from, step-by-step walkthroughs (a crash, a freeze, a deploy, the backup, a night of housekeeping, a reboot), where things are on the VPS, a cheat sheet | long; read the big picture first, the rest when you need it |
| 🐍 [code.md](code.md) | How the code works: the layers, the discord.py pieces used, startup and shutdown, the life of a command and of a button click, every background loop, how errors travel, the tests, recipes for adding things | medium |
| 📁 [files.md](files.md) | Every file of the repo, one by one: what it does and the main functions inside | reference |
| 🐘 [database-commands.md](database-commands.md) | Copy-paste commands for the database: backups, restores, upgrades, the dev copy | reference |
| 🗃️ [state/README.md](../state/README.md) | Every file LalaBot keeps on the VPS, and who writes it | short |
| 📝 [TODO.md](../TODO.md) | What's planned or considered, with the reasons for and against | short |

## 🧭 A reading order for catching up

1. [how-it-works.md](how-it-works.md): "The big picture" and the "Quick map" table. That's the *why* of everything
   else.
2. [code.md](code.md), top to bottom.
3. [files.md](files.md): skim the tree, then open the files you care about next to their section.
4. The code itself. Every module starts with a docstring saying what it's for, and the functions explain themselves
   in theirs. The tests in [tests/](../tests/) show what each piece is expected to do, with real inputs.

## ✍️ Keeping the docs true

The docs describe the code as it is, so a change to what LalaBot does should change them in the same commit:

- a new or changed command, alert or loop → [README.md](../README.md), and the matching section of
  [how-it-works.md](how-it-works.md);
- a new file, or a file's job changed → [files.md](files.md);
- a new kind of moving part (a new kind of button, a new way of storing things) → [code.md](code.md);
- a new file in `state/` → [state/README.md](../state/README.md).

They're plain Markdown, which GitHub renders, the diagrams (Mermaid) included, so they need no build step or
docs site.
