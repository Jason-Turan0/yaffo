# Faces & People

Yaffo detects faces during indexing and lets you assign those faces to people.
After that, you can browse a person's faces or filter the library by people.

This page explains the concepts. For the hands-on, step-by-step workflow of
clearing the unassigned pile, see [Assigning Faces](assigning-faces.md).

## Explore the Face Review Page

<div class="annotated-screenshot" markdown="1">

![The Faces page showing a cluster of unassigned faces with assignment controls](assets/faces-and-people/faces-review.webp)

<div class="screenshot-annotation" data-x="95.9" data-y="4.8" data-region="24.1 2.3 73.3 6.8" markdown="1">

### Unassigned Count

How many unassigned faces are left to review.

</div>

<div class="screenshot-annotation" data-x="18.3" data-y="7.5" data-region="2.6 5 17.2 11" markdown="1">

### Assign or Ignore

Choose a person, then **Assign Selected**, or **Ignore Selected** for faces you don't want to track.

</div>

<div class="screenshot-annotation" data-x="18.3" data-y="20.1" data-region="2.6 17.6 17.2 5.4" markdown="1">

### Create Person

Create a person on the fly while assigning faces. [Read about people](#create-people).

</div>

<div class="screenshot-annotation" data-x="18.3" data-y="27" data-region="2.6 24.5 17.2 14.8" markdown="1">

### Keyboard Shortcuts

Number keys assign selected faces to the listed people; the gear chooses them.

</div>

<div class="screenshot-annotation" data-x="18.3" data-y="58.9" data-region="2.6 57.8 17.2 2.1" markdown="1">

### Include Ignored Faces

Faces that you or Yaffo ignored leave the review pile but stay in your library.
Tick this to bring them back into the groups, marked **Ignored**.

</div>

<div class="screenshot-annotation" data-x="18.3" data-y="63.7" data-region="2.6 61.2 17.2 7.9" markdown="1">

### Grouping

**Group by** and **Similarity Threshold** control how faces are clustered. [Read about grouping](#understand-the-face-review-page).

</div>

<div class="screenshot-annotation" data-x="95.9" data-y="12.9" data-region="24.1 10.4 73.3 24.6" markdown="1">

### Cluster

A group of similar faces. Every face starts selected; click one to leave it out.

</div>

</div>

## Understand the Face Review Page

The **Faces** page shows unassigned faces. The goal is to empty that pile over
time. Ignoring a face takes it out of the pile, not out of your library: tick
**Include ignored faces** in **Filters** to bring ignored faces back into the
groups, marked **Ignored**, ready to assign if you change your mind.

Yaffo groups faces in two ways:

- **Group by People:** shows faces that look like people already in your library.
  The **People** filter narrows them to faces that match the people you pick.
- **Group by Similarity:** clusters visually similar unassigned faces together.
  Clusters have no person, so the **People** filter is hidden in this mode.

The **Similarity Threshold** controls how strict grouping should be. Higher
values create tighter, cleaner groups. Lower values create larger, looser groups.

A practical first pass is:

1. Start with **Group by Similarity** at a high threshold.
2. Assign the biggest obvious clusters first.
3. Lower the threshold as the remaining groups get smaller.
4. Switch to **Group by People** after you have several known people.
5. Ignore low-quality faces that are blurry, partial, or not useful.

Refreshing between passes can help because Yaffo reclusters the remaining
unassigned faces. See [Assigning Faces](assigning-faces.md) for how to do all of
this in practice.

## Create People

Open **People** to create and manage people.

<div class="annotated-screenshot" markdown="1">

![The People page showing named people as cards, above people Yaffo suggests naming](assets/faces-and-people/people-list.webp)

<div class="screenshot-annotation" data-x="86.1" data-y="5.6" data-region="87.6 3.8 9.8 3.8" markdown="1">

### Add Person

Create a person with a name and optional gender and birthdate.

</div>

<div class="screenshot-annotation" data-x="95.9" data-y="15.7" data-region="80.2 14 17.2 3.5" markdown="1">

### Search People

Type part of a name to narrow the cards.

</div>

<div class="screenshot-annotation" data-x="13.6" data-y="21.7" data-region="2.6 19.2 12.6 25.7" markdown="1">

### Person

Click a card to review that person's faces. [Read about reviewing faces](#review-a-persons-faces).

</div>

<div class="screenshot-annotation" data-x="16" data-y="24.8" data-region="12.2 20.1 2.3 3.3" markdown="1">

### Edit or Delete

Open the **⋯** menu to change a person's details, or to delete the person.

</div>

<div class="screenshot-annotation" data-x="97.4" data-y="51.6" data-region="1.1 49.1 97.7 49.2" markdown="1">

### People You May Know

Faces that keep turning up without a name. [Read about naming them](#name-people-yaffo-suggests).

</div>

</div>

Each person can have:

- a name;
- an optional gender;
- an optional birthdate.

A birthdate helps Yaffo compare a person's faces from similar life stages. Gender
is used by the gallery's gender filter. Neither field is required.

You can also create a person on the fly while assigning faces, using the
**Create Person** box in the Faces sidebar.

## Name People Yaffo Suggests

When the same unknown face keeps turning up on different days, Yaffo suggests that
person under **People you may know**. Each card shows a few of their faces and how
many photos and days they appear in. Point at a face, or tap it on a phone, to see
the whole photo.

- **Add a name** and click **Save** to assign the whole group. Pick someone you've
  already added, or type a new name and choose **Add**. If **Auto-assign faces** is
  on, Yaffo then checks your other unassigned faces for that person too.
- **See all faces** opens the whole group, so you can check it before naming it.
- **⋯** → **Don't suggest again** ignores those faces and stops suggesting that
  person. Ignored faces stay in your library, as described
  [above](#understand-the-face-review-page).

### Check a Group Before Naming It

**See all faces** shows the faces least like the rest first, so any that don't belong
are easy to spot. Every face starts selected:

1. Click a face that isn't this person to leave it out. Click it again to put it back.
2. To see the photo a face came from, point at the face, or tap its **ⓘ** button on
   a phone or tablet.
3. Add a name and click **Save**. Only the selected faces are assigned.

Yaffo remembers the faces you left out and won't assign them to that person
automatically. You can still assign them yourself.

The built-in **Suggest people** automation looks for new suggestions after photos
are indexed and once a day. Under **Library** → **Automations** → **Suggest people**,
you can turn it off, which also hides the suggestions, or change **Days seen before
suggesting** under **Configuration**. A lower number finds people sooner but suggests
more strangers. While your library covers fewer than 30 days, Yaffo uses 2.

## Review a Person's Faces

Click a person's card on the **People** page to open that person's face page. From
there, you can:

- see all faces assigned to the person;
- filter by similarity;
- select incorrect faces;
- click **Remove Selected** to remove wrong assignments.

Removing a face from a person does not delete the original photo. It only removes
that face assignment.

## Choose a Person's Cover

The picture on a person's card is their cover. Yaffo picks a bright, sharp one where
they're facing the camera, and prefers photos of them alone. It looks again in the
background when you open **People** after someone's faces have changed, so a new cover
appears the next time you open the page.

To choose the cover yourself, click the person's card, select one face, and click **Use
as Cover**. Yaffo keeps your choice until you click **Let Yaffo Pick the Cover**, or
until that face no longer belongs to the person.

If the photo can't be read, for example because its drive isn't connected, the card
shows a closer crop of the face instead.

## Automatic Assignment

The built-in **Auto-assign faces** automation runs when a photo is indexed. It
compares each detected face with your known people and assigns it when the best
match passes the **Match threshold** and is clearly ahead of anyone else.

Open **Library** → **Automations** → **Auto-assign faces** to turn the automation on
or off and change its settings under **Configuration**.

<div class="annotated-screenshot" markdown="1">

![The Auto-assign faces configuration with a match threshold slider and two options](assets/faces-and-people/auto-assign-settings.webp)

<div class="screenshot-annotation" data-x="51.6" data-y="25.8" data-region="3.2 23.3 49.9 15.7" markdown="1">

### Match Threshold

How alike a face must look to someone. Higher is stricter: fewer assignments, and fewer mistakes.

</div>

<div class="screenshot-annotation" data-x="51.6" data-y="43.9" data-region="3.2 41.5 49.9 4.8" markdown="1">

### What to Expect

What this setting would do with faces you've already assigned. It updates as you move the slider.

</div>

<div class="screenshot-annotation" data-x="51.6" data-y="55.2" data-region="3.2 52.7 49.9 5.8" markdown="1">

### Several Matches

Always use the best match, even when someone else is a close second.

</div>

<div class="screenshot-annotation" data-x="51.6" data-y="67.4" data-region="3.2 64.9 49.9 5.8" markdown="1">

### Ignore Strangers

Hide faces that look like nobody you know. [Read about ignoring strangers](#ignore-strangers-automatically).

</div>

</div>

New libraries start at a **Match threshold** of 40%. Raise it if Yaffo assigns faces to
the wrong people.

By default, a face that looks almost equally like two people stays unassigned for you
to review. Turn on **Assign when multiple people match** to always use the best match.

The line under the slider shows how many of your assigned faces Yaffo would assign, how
many it would leave for you, and how many would go to someone other than their current
person. Hover over the info icon, or tap it on a phone, for the full breakdown. Review
automatic results periodically, especially while each person has only a few examples.

### Ignore Strangers Automatically

Turn on **Ignore faces that look like nobody you know** to keep strangers out of your
unassigned faces. It's off by default, and works best once you've added the people you
care about. It applies to newly indexed photos. To clear out older unassigned faces too,
click **Run…** on the automation.

Yaffo sometimes ignores someone who matters, such as a person you haven't added yet or a
blurry face. You can get them back:

- if they keep turning up, Yaffo suggests them under
  [People you may know](#name-people-yaffo-suggests);
- tick **Include ignored faces** on the **Faces** page to find and assign them;
- on a photo's page, click the face to assign it, or click **Clear** to return it to your
  unassigned faces.

Yaffo never changes faces you ignored yourself.
