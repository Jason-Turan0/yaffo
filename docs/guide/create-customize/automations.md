# Automations

Automations are background behaviors that run on their own — either on a schedule
or in response to something happening, such as a photo being indexed. They are how
Yaffo keeps a library tidy without you clicking through the same steps by hand.

Open **Library** → **Automations**.

## Explore the Page

<div class="annotated-screenshot" markdown="1">

![The Automations page with the system, custom, and service entries in the sidebar, and a selected automation's details and run history](assets/automations/automations-list.webp)

<div class="screenshot-annotation" data-x="18.6" data-y="25.6" data-region="2.8 23.1 17.4 69.4" markdown="1">

### Automation List

The sidebar groups automations under **System**, **Syncs**, and **Custom**.
Custom photo services appear under **Services** after you add one and are
marked **Draft** until you publish them; selecting one opens its builder. An
**ON** badge marks enabled automations. Select an automation to see its
setup and run history. [Read about photo services](#add-a-photo-service).

</div>

<div class="screenshot-annotation" data-x="94.3" data-y="9.9" data-region="63.4 8.4 32.4 3.1" markdown="1">

### Switch and Actions

Turn the automation on or off, or **Run…** it on demand. A custom automation
also has **Edit**, **Edit details**, and **Delete**.
[Read about custom automations](#create-a-custom-automation).

</div>

<div class="screenshot-annotation" data-x="95.7" data-y="20.3" data-region="21.5 17.8 75.7 5.3" markdown="1">

### When

Expand **When** to see and edit the automation's schedules and events.
[Read about triggers](#triggers-when-an-automation-runs).

</div>

<div class="screenshot-annotation" data-x="95.7" data-y="27.7" data-region="21.5 25.2 75.7 7.7" markdown="1">

### Run History

Every run is recorded here with its status and time.
[Read about runs](#run-and-review).

</div>

</div>

## Kinds of Automation

**New automation** offers four choices:

| Choice | Use it for |
|---|---|
| **Custom** | A rule written from your description, such as tagging matching photos. |
| **Import from…** | Copying photos into your library from a folder, photo service, or paired device. |
| **Send to…** | Keeping selected library photos copied to a folder or photo service. |
| **Add a new service…** | Building a reusable import or send integration for another photo service. |

Preset syncs are configured with forms. The model and key under
[Settings → AI Generation](../reference-maintenance/settings.md#ai-generation)
are used when building custom automations, selection rules, and services.

## System Automations

System automations ship with Yaffo and cover its routine upkeep. They can be
enabled, disabled, and tuned, but not deleted. They include:

- **Assign location name** — names a photo's location from GPS when it is indexed.
- **Auto-assign faces** — [assigns new faces](../organize-review/faces-and-people.md#automatic-assignment)
  to people that already match, and can ignore faces that look like nobody you know.
- **Duplicate scan** — looks for duplicate photos.
- **Export photo tag** — [writes selected metadata into the original files](#write-metadata-back-to-files).
- **File sync** — keeps the index in step with your media folders.
- **Geotag from neighbors** — fills in missing GPS from nearby photos taken close
  in time.
- **Prepare photo search** — looks at each new photo and video once, so you can
  [find it by describing it](../library-basics/browsing-filtering.md#search-by-description),
  and gives it the [labels](../organize-review/labels.md) that fit.
- **Suggest people** — finds unknown faces that keep turning up, for you to
  [name on the People page](../organize-review/faces-and-people.md#name-people-yaffo-suggests).

Select a system automation to turn its switch on or off or **Run…** it on demand.
Open **When** to edit its triggers and **Configuration** to adjust its settings,
such as a similarity threshold.

### Write Metadata Back to Files

Yaffo stores your organization in its database. **Export photo tag** can also
write selected information into the original media files so other applications
can read it. This changes files in your media directories; it does not create
exported copies like a **Send to…** sync.

Open **Library** → **Automations** → **Export photo tag**, then expand
**Configuration**. All five export options are off by default:

| Option | Written to the file |
|---|---|
| **Export Location Tags** | The assigned location name, rather than GPS coordinates. |
| **Export People Tags** | Names of people assigned to faces in the photo. People tags are not written to videos. |
| **Export Labels** | The names of its labels as keywords. |
| **Export Custom Tags** | Manual tags as keywords: `name: value`, or just `name` when there is no value. |
| **Export Favorite** | A `Favorite` keyword when the item is marked as a favorite. |

Choose the fields you want and click **Save**. Turn the automation on and check
**When** for its triggers. With the photo-modified event trigger, later changes
to affected items write the enabled fields. To write metadata for existing
items, choose **Run…** and review its scope before starting. Check **Run
history** afterwards; if a write fails, check that the original is available,
writable, and in a supported format.

Write-back supports JPEG, PNG, HEIC/HEIF, and supported video containers. Metadata
fields vary by format and by what another application can read. This automation
does not export capture-date corrections, GPS coordinates, or album membership.

Turning an export option off stops future writes for that field; it does not
remove metadata already written. Do not rely on deleting a tag or unmarking a
favorite in Yaffo to erase its embedded value: keyword writes through ExifTool
merge with existing keywords. If you need to remove embedded metadata, inspect
the original file in a metadata editor.

## Create a Custom Automation

Click **New automation**, choose **Custom**, and give it a name. Describe what it
should do in plain language — *"tag every photo imported in the last day as New
arrival"* — and the assistant writes the automation for you.

While you build it, your work is a draft:

- **Publish draft** makes the draft the live version that actually runs.
- **Discard** throws the draft away.

Use **Edit details** to change the name or description, and **Delete** to remove a
custom automation.

## Import and Export Photos

Follow [Importing Photos](importing.md) to copy photos from a folder, photo
service, or paired device into your library. Follow [Exporting Photos](exporting.md)
to send selected library photos to a folder or photo service. Both walkthroughs
cover setup, previews, enabling the sync, and monitoring transfers.

Each sync has one direction. Creating an import and a send sync for the same
service does not make a two-way mirror.

## Add a Photo Service

For a service outside the built-in choices, follow [Creating a Photo Service](photo-services.md).
The walkthrough covers building, connecting, testing, and publishing a reusable
service before creating an import or send sync.

## Test Before Publishing

Before you turn a custom automation loose on your whole library, try it on a small
part of it. Click **Test…** in the editor and pick a file or folder.

The test is a safe dry-run:

- It runs the automation against only the indexed photos at or under the path you
  chose.
- It shows what the automation *would* do — such as which photos it matched —
  without actually changing anything.
- Nothing is written and no run is recorded in the automation's history.

<div class="annotated-screenshot" markdown="1">

![A custom automation editor showing its conversation, published code, and safe dry-run result](assets/automations/automation-test.webp)

<div class="screenshot-annotation" data-x="46" data-y="15.1" data-region="1.4 12.6 46.1 51.6" markdown="1">

### Conversation

Describe what the automation should do, and the assistant writes or changes it. [Read about custom automations](#create-a-custom-automation).

</div>

<div class="screenshot-annotation" data-x="95.6" data-y="16.5" data-region="51.1 14 46.1 33.2" markdown="1">

### Code

The code the assistant wrote. It runs only on indexed photos.

</div>

<div class="screenshot-annotation" data-x="59.7" data-y="50.1" data-region="51.1 48.4 7.1 3.5" markdown="1">

### Test

Choose a file or folder to run a safe dry-run on.

</div>

<div class="screenshot-annotation" data-x="95.6" data-y="55.5" data-region="51.1 53 46.1 18" markdown="1">

### Test Result

What the automation would do, such as its queries and moves. Nothing is written and no run is recorded.

</div>

<div class="screenshot-annotation" data-x="95.3" data-y="5.2" data-region="80.9 3.5 15.8 3.5" markdown="1">

### Back to Automation

Returns to the automation's details and run history.

</div>

</div>

You can test either the working **draft** or the currently **published** code, so
you can check a change before publishing it. Once the results look right, use
**Publish draft** to make it live.

## Triggers: When an Automation Runs

Open **When** to inspect and edit an automation's triggers. You can add one or
several:

- **Schedule** — run on a repeating clock, set with a cron expression (for
  example, every night at 2 AM). Yaffo validates the expression as you type.
- **Event** — run when something happens in Yaffo, such as a photo being indexed.

<div class="annotated-screenshot" markdown="1">

![The trigger editor with a new hourly schedule ready to save](assets/automations/automation-triggers.webp)

<div class="screenshot-annotation" data-x="97.1" data-y="16.4" data-region="1.4 15.5 97.1 1.9" markdown="1">

### Trigger List

The automation's triggers. With none, it runs only when you start it.

</div>

<div class="screenshot-annotation" data-x="95.6" data-y="29.8" data-region="2.9 27.3 94.1 17" markdown="1">

### Schedule

Choose a common schedule or write a cron expression. **Runs** says when it will run.

</div>

<div class="screenshot-annotation" data-x="95.6" data-y="48.3" data-region="2.9 45.8 94.1 13.6" markdown="1">

### Scope

Which media the run covers, such as everything in your media folders.

</div>

<div class="screenshot-annotation" data-x="21.4" data-y="62.9" data-region="2.9 60.8 19.9 4.3" markdown="1">

### Save or Cancel

**Save schedule** adds it to the automation's triggers; **Cancel** discards it.

</div>

</div>

New syncs start with a nightly schedule. Album send syncs also react to membership
changes and library deletions; bursts of edits are combined into one run. Paired
device imports also react when their device comes online. An automation with no
triggers runs only when you start it manually.

## Run and Review

Use **Run…** for system and custom automations, or **Run now** for an enabled sync.
**Test** on a sync previews the current setup without copying or removing files;
its preview has a pager when more photos are available.

Every run — scheduled, event-driven, or manual — is recorded under **Run
history**, with a status such as **COMPLETED** and a timestamp. If an automation
misbehaves, check its run history first to see what happened and when. A run that
failed or finished with errors has an **Ask Yaffo** icon at the end of its row;
it opens the [assistant](../start-here/ask-yaffo.md) with that run attached.

For a sync, expand **Items** to search individual photos, filter by status, and
read the reason for a failure or protected copy. Use **Retry failed** after
fixing the problem. If an account needs sign-in again, completing that sign-in
also fixes the other syncs using the same account. Turn a sync's switch off to
pause automatic runs.

## Related

Several system automations power features documented elsewhere:

- [Labels](../organize-review/labels.md) — Prepare photo search.
- [Locations & Map](../organize-review/locations.md) — Assign location name and
  Geotag from neighbors.
- [Finding Duplicates](../organize-review/duplicates.md) — Duplicate scan.

See the [Settings Reference](../reference-maintenance/settings.md) for media
directory paths, AI model selection, and API keys.
