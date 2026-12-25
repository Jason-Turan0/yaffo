# Labels

A label is a saved search. Describe what you're looking for once, such as `beach` or
`kids building a sandcastle`, and Yaffo gives the label to every photo and video that
fits, including the ones you add later.

Use a [search](../library-basics/browsing-filtering.md#search-by-description) to find
something once. Save it as a label when you want to:

- filter by it, together with people, dates, and places;
- use it in an [automation](../create-customize/automations.md);
- write it [into your files](../create-customize/automations.md#write-metadata-back-to-files)
  as a keyword.

## Create a Label

1. On **Home**, search for what the label should find, such as `beach`.
2. Click **Save as label**.
3. Check where the line is. Photos above it get the label.
4. Click **Save**. Yaffo takes you back to your search.

If you already have a label for that search, the button says **Edit label** instead.

<div class="annotated-screenshot" markdown="1">

![The page for a new label, with a line between the photos that get it and those that don't](assets/labels/new-label.webp)

<div class="screenshot-annotation" data-x="25.2" data-y="22.7" data-region="3.8 20.2 22.9 6.7" markdown="1">

### Label Name

What the label is called in filters and on photos. Changing it doesn't change which photos match.

</div>

<div class="screenshot-annotation" data-x="49.2" data-y="22.7" data-region="27.8 20.2 22.9 6.7" markdown="1">

### Looks For

The description Yaffo matches photos against. [Read about good descriptions](#describe-what-the-label-looks-for).

</div>

<div class="screenshot-annotation" data-x="81.8" data-y="22.4" data-region="51.8 20.2 31.5 4.5" markdown="1">

### Slider

Moves the line, and shows how many photos get the label.

</div>

<div class="screenshot-annotation" data-x="95.9" data-y="77.7" data-region="2.6 76.8 94.8 1.8" markdown="1">

### The Line

Photos above it get the label. [Read about moving it](#choose-where-the-line-goes).

</div>

</div>

### Choose Where the Line Goes

Photos are in order, best match first. The line starts where your search stopped. To
move it:

- **Click the last photo that fits.** The line moves to just after it.
- **Drag the slider.** While you drag, a small strip shows the photos on both sides of
  the line.
- **Press an arrow key** while the slider is selected, to move one photo at a time.

Good and wrong photos often mix near the line, so a few mistakes are normal. Move the
line up if wrong photos would be a problem, for example when an automation uses the
label. Move it down if missing photos would be worse.

The label page always shows your whole library, even if you had filters on when you
clicked **Save as label**.

### Describe What the Label Looks For

**Looks for** starts as the words you searched for. Change it and press **Enter** to
match your photos again; the line then moves to a new suggestion.

- Describe what is visible: `people kayaking on a lake` works better than `summer trip`.
- For activities and scenes, a short phrase usually works better than one word.
- Names don't work. Yaffo doesn't know who Maya is here; filter by
  [people](faces-and-people.md) instead.

## Edit or Delete a Label

Choose the label under **Label** in the filter sidebar and click **Apply Filters**.
Then click **Edit label** beside the photo count.

You can rename the label, change what it looks for, and move the line. **Delete**
removes the label from all your photos. It doesn't delete any photos.

## Filter by Label

The **Label** filter lists each label with how many photos have it. Choose one or more,
then pick whether photos should match **any** or **all** of them.

You can also type part of a label's name in the search box and pick it from the
suggestions.

## Labels on New Photos

The built-in **Prepare photo search** automation looks at each new photo and video once.
It runs every hour and after photos are indexed, and gives them the labels that fit. For a
video, one matching moment is enough.

New libraries start with 15 labels: `beach`, `birthday party`, `cat`, `christmas`,
`concert`, `document`, `dog`, `fireworks`, `flowers`, `food`, `halloween`, `mountains`,
`snow`, `sunset`, and `wedding`. Edit or delete them like your own.

## See a Photo's Labels

Open a photo to see its labels in the **Labels** section.

![A photo's Labels section](assets/labels/media-labels.webp)

You can't add or remove a label on a single photo. To mark individual photos, use a
[tag](../library-basics/photo-details.md#edit-tags) or an [album](albums.md).

## Labels from Earlier Versions

Labels used to be managed in **Settings**. When you update, Yaffo keeps the ones that
photos or automations use and removes the rest. Each photo keeps its old labels until
**Prepare photo search** has looked at it, then gets the ones that fit now. Some photos
will gain or lose a label.
