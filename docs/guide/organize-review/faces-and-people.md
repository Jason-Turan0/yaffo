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

Ignored faces leave the review pile but stay in your library. Tick this to bring
them back into the groups, marked **Ignored**.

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

![The People page showing each person's details and assigned-face counts](assets/faces-and-people/people-list.webp)

<div class="screenshot-annotation" data-x="86.1" data-y="14.1" data-region="87.6 9.4 9.8 9.4" markdown="1">

### Add Person

Create a person with a name and optional gender and birthdate.

</div>

<div class="screenshot-annotation" data-x="11" data-y="49.2" data-region="2.3 46.9 7.2 4.7" markdown="1">

### Person

Click a name to review that person's faces. [Read about reviewing faces](#review-a-persons-faces).

</div>

<div class="screenshot-annotation" data-x="80.2" data-y="32.3" data-region="56.2 29.8 25.5 66" markdown="1">

### Face and Photo Counts

How many faces are assigned to each person, and how many photos they appear in.

</div>

<div class="screenshot-annotation" data-x="90.2" data-y="49.2" data-region="82.9 47.1 5.8 4.2" markdown="1">

### Edit and Delete

Change a person's details, or delete the person.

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

## Review a Person's Faces

Click a person in the **People** table to open that person's face page. From
there, you can:

- see all faces assigned to the person;
- filter by similarity;
- select incorrect faces;
- click **Remove Selected** to remove wrong assignments.

Removing a face from a person does not delete the original photo. It only removes
that face assignment.

## Automatic Assignment

The built-in **Auto-assign faces** automation runs when a photo is indexed. It
compares each detected face with your known people and assigns it when the best
match passes the **Match threshold** and is clearly ahead of anyone else.

By default, a face that looks almost equally like two people stays unassigned
for you to review. You can instead enable **Assign when multiple people match**
to always use the best match. A higher threshold makes fewer, more confident
assignments.

Open **Library** → **Automations** → **Auto-assign faces** to enable or disable
the automation and change those settings under **Configuration**. As you move the
slider, Yaffo shows what that setting would do with the faces you've already
assigned: how many it would assign, how many it would leave for you, and how many
would go to someone other than their current person. Hover over the info icon, or
tap it on a phone, for the full breakdown. Review automatic results periodically,
especially while each person has only a few examples.
