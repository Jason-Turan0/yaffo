"""The code of every task. Workers import this package, which registers them all.

Other processes must not import it: they queue work with the declarations in
yaffo/lib/task_refs.py."""
from yaffo.tasks.implementations import (  # noqa: F401 - registers the tasks
    assign_faces_to_person,
    assign_location_name_automation,
    assistant_run,
    auto_assign_faces_automation,
    complete_job,
    dispatch_event,
    dispatcher,
    duplicate_scan,
    export_photo_tag,
    file_sync,
    fill_media_sizes,
    find_duplicates,
    generate_adapter,
    generate_automation,
    generate_page,
    generate_theme,
    geotag_from_neighbors_automation,
    import_photo,
    index_photo,
    index_stage,
    orphaned_jobs,
    pick_covers,
    prepare_search,
    regenerate_thumbnails,
    remove_duplicates,
    run_automation,
    suggest_people,
    sync_run,
)
