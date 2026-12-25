type I18nConfig = {
    locale: string;
    fallbackLocale: string;
    resourceUrl: string;
};

type I18nService = {
    locale: string;
    t(key: string, options?: Record<string, unknown>): string;
    number(value: number, options?: Intl.NumberFormatOptions): string;
    percent(value: number, options?: Intl.NumberFormatOptions): string;
    date(value: string | number | Date, options?: Intl.DateTimeFormatOptions): string;
    relativeTime(
        value: number,
        unit: Intl.RelativeTimeFormatUnit,
        options?: Intl.RelativeTimeFormatOptions,
    ): string;
    list(values: Iterable<string>, options?: Intl.ListFormatOptions): string;
};

type TranslationCatalog = Record<string, Record<string, unknown>>;

type I18nextLike = {
    init(options: {
        lng: string;
        fallbackLng: string;
        resources: Record<string, TranslationCatalog>;
        ns: string[];
        defaultNS: string;
        interpolation: { escapeValue: boolean };
    }): Promise<unknown>;
    t(key: string, options?: Record<string, unknown>): string;
};

type AppConfig = {
    urls: Record<string, string>;
    buildUrl(endpoint: string, params?: Record<string, string | number | undefined>): string;
    i18n: I18nConfig;
    /** Session CSRF token (base.html); fetch/htmx attach it automatically, a
     *  natively submitted form must carry it as a `csrf_token` field. */
    csrfToken?: string;
};

type NotificationType = 'success' | 'error' | 'warning' | 'info';

type NotificationAction = {
    label: string;
    /** A data-icon name shown before the label (e.g. 'assistant'). */
    icon?: string;
    run(message: string): void;
};

type NotificationApi = {
    setErrorAction?(action: NotificationAction | null): void;
    show(message: string, type?: NotificationType, duration?: number, offerAction?: boolean): void;
    hide(): void;
    flash(message: string, type?: NotificationType, duration?: number): void;
    showPendingFlash(): void;
    success(message: string, duration?: number): void;
    error(message: string, duration?: number): void;
    failure(message: string, duration?: number): void;
    warning(message: string, duration?: number): void;
    info(message: string, duration?: number): void;
};

type ConfirmDialogOptions = {
    title?: string;
    message?: string;
    confirmText?: string;
    cancelText?: string;
    confirmClass?: string;
};

type ConfirmDialogApi = (options: ConfirmDialogOptions) => Promise<boolean>;

type NavPagesBarApi = {
    syncNavbarHeight(): void;
    applyMenu(open: boolean): void;
    closeContextPanels(): void;
    /** Re-park every registered panel on the correct side of the breakpoint. */
    syncMode(): void;
    /** The one media query that means "the shell is narrow". */
    NARROW_QUERY: string;
};

type ModalControl = {
    element: HTMLElement;
    formElement: HTMLFormElement | null;
    close(): void;
    open(): void;
    setFormAction(url: string): void;
};

type ModalApi = {
    init(modalId: string): ModalControl;
};

type FileBrowserApi = {
    init(): void;
};

type FolderPickerMode = 'folder' | 'file' | 'any';

type FolderPickerOptions = {
    mode?: FolderPickerMode;
    startPath?: string | null;
};

type PickFolderApi = (options?: FolderPickerOptions) => Promise<string | null>;

type FolderPickerRoot = {
    name: string;
    path: string;
};

type FolderPickerEntry = {
    name: string;
    path: string;
    is_dir: boolean;
};

type FolderPickerListResponse = {
    path: string | null;
    parent: string | null;
    error?: string;
    roots?: FolderPickerRoot[];
    entries?: FolderPickerEntry[];
};

type OverlayPlacement = 'top' | 'bottom' | 'left' | 'right';

type OverlayOptions = {
    placement?: OverlayPlacement;
    offset?: number;
    closeOnEsc?: boolean;
    closeOnOutsideClick?: boolean;
};

type OverlayControl = {
    overlay: HTMLElement;
    close(): void;
    reposition(): void;
};

type OverlayApi = {
    init(targetElementId: string, overlayContent: string, options?: OverlayOptions): OverlayControl;
};

type ChatMessage = {
    type: string;
    content: string;
    [key: string]: unknown;
};

type ChatStatusBody = {
    status: string;
    started_at?: string | null;
    messages?: ChatMessage[];
    [key: string]: unknown;
};

type ChatSendResult = {
    ok: boolean;
    error?: string;
};

type ChatDialogOptions = {
    startStatus: string;
    statusUrl(): string;
    onSend(message: string): Promise<ChatSendResult>;
    onCancel?: () => Promise<unknown>;
    onStatus?: (body: ChatStatusBody) => void;
    onSettled?: (body: ChatStatusBody) => void;
    onPhase?: (status: string) => void;
    runningStatus?: string;
    cancelConfirm?: Pick<ConfirmDialogOptions, 'title' | 'message' | 'confirmText'>;
    pollIntervalMs?: number;
    pollRetryMs?: number;
    renderMessages?: (messages: ChatMessage[]) => Node[];
    afterCancel?: () => void;
};

type ChatDialogApi = {
    enterRunning(): void;
    isRunning(): boolean;
    load(): void;
    clear(nodes: Node[]): void;
};

type DateUtils = {
    format(isoDate: string | null | undefined, options?: Intl.DateTimeFormatOptions): string;
    formatWithTime(isoDate: string | null | undefined, options?: Intl.DateTimeFormatOptions): string;
    formatRelative(isoDate: string | null | undefined): string;
};

type UtilsNamespace = {
    locale?: string;
    initImageFallbacks?: () => void;
    initLocalDateTimes?: () => void;
    formatLocalDateTimes?: (root?: Document | Element) => void;
    date?: DateUtils;
};

type IntlDateInputControl = {
    setValue(isoValue: string | null | undefined): void;
    sync(): boolean;
};

type IntlDateInputApi = {
    formatValue(isoValue: string | null | undefined, locale: string): string;
    formatPartial(rawValue: string, locale: string): string;
    init(root: HTMLElement, i18n: I18nService): IntlDateInputControl;
    initAll(i18n: I18nService, root?: ParentNode): IntlDateInputControl[];
    parseDate(rawValue: string, locale: string): string | null;
    placeholder(locale: string): string;
};

type PercentageSliderApi = {
    init(sliderDom: Element): void;
    initAll(): void;
};

type MultiSelectApi = {
    initAll(): void;
};

type SearchableSelectApi = {
    initAll(i18n: I18nService): void;
};

type CronBuilderDeps = {
    i18n: I18nService;
    document?: Document;
};

type CronBuilderApi = {
    initAll(scope?: Document | Element): void;
    describeCron(cron?: string): string;
    reset(root: CronBuilderRoot | null): void;
    setCron(root: CronBuilderRoot | null, cron: string): void;
};

type SelectionState = {
    /** True when the user pressed "Select all": the whole scope (every album
     *  member / every photo matching the filters), including rows never rendered.
     *  The host posts the scope plus `excluded`, not an enumeration of ids. */
    all: boolean;
    /** The explicitly ticked card ids. Empty when `all` is true. */
    ids: string[];
    /** Ids unticked OUT of the scope. Only meaningful when `all` is true: the
     *  selection is "everything, except these". Empty otherwise. */
    excluded: string[];
};

// The selection is carried on the URL (select / select_id / exclude_id), so the
// server renders it and the POST reads it; this component only keeps the URL, the
// page's links and the action forms in step as the user clicks.

type SelectionBarOptions = {
    /** CSS selector for the grid whose cards carry data-select-id. */
    grid: string;
    /** CSS selector for the bar rendered by the selection_bar macro. */
    bar: string;
    /** Size of the whole scope, so a "select all" shows a truthful count. */
    totalCount?: number;
    onChange?: (state: SelectionState) => void;
};

type SelectionBarApi = {
    getState(): SelectionState;
    /** The querystring (selection included) that action forms post to. */
    actionQuery(): string;
};

type SelectionBarComponent = {
    init(options: SelectionBarOptions): SelectionBarApi | null;
};

/** A face's detection box, in source-image pixels. */
type FaceRegion = {
    top: number;
    right: number;
    bottom: number;
    left: number;
};

type PhotoOrganizerComponents = {
    initAll?: () => void;
    fileBrowser?: FileBrowserApi;
    modal: ModalApi;
    selectionBar?: SelectionBarComponent;
    overlay?: OverlayApi;
    initChatDialog?: (id: string, options: ChatDialogOptions) => ChatDialogApi | null;
    initNavPagesBar?: (i18n: I18nService, config: AppConfig) => NavPagesBarApi | undefined;
    navPagesBar?: NavPagesBarApi;
    intlDateInput?: IntlDateInputApi;
    multiSelect?: MultiSelectApi;
    searchableSelect?: SearchableSelectApi;
    percentageSlider?: PercentageSliderApi;
    initSliders?: (i18n: I18nService) => void;
    initDropdownMenus?: () => void;
    closeDropdownMenus?: (except?: Element | null) => void;
    initFacePreview?: (
        container: HTMLElement, i18n: I18nService, config: AppConfig, detailsFor?: (faceEl: HTMLElement) => Node[],
    ) => void;
    cronBuilder?: CronBuilderApi;
    createCronBuilder: (deps: CronBuilderDeps) => CronBuilderApi;
    initCronBuilder?: (deps: CronBuilderDeps) => CronBuilderApi;
};

type FavoriteNamespace = {
    init?(i18n: I18nService, config: AppConfig): void;
};

type TimelineMonthEntry = {
    year: number;
    month: number;
    count: number;
    offset: number;
    /** Rail position of the month's band, 0-100 (0 = newest); server-computed. */
    top: number;
    height: number;
};

type TimelineScrubberNamespace = {
    monthAtFraction?: (months: TimelineMonthEntry[], fraction: number) => TimelineMonthEntry;
    pageForMonth?: (month: TimelineMonthEntry, pageSize: number) => number;
    railPercentForDate?: (months: TimelineMonthEntry[], isoDate: string) => number | null;
    jumpUrl?: (month: TimelineMonthEntry, pageSize: number, href: string) => string;
    init?: (i18n: I18nService, config: AppConfig) => void;
};

type TimelineStreamNamespace = {
    mergeContinuations?: (timeline: Element, i18n: I18nService) => void;
    init?: (i18n: I18nService, config: AppConfig) => void;
};

type CompactLayoutNamespace = {
    rows: (ratios: number[], width: number, gap: number, target: number) => { start: number, end: number, height: number }[];
    layout?: () => void;
    init?: () => void;
};

type MediaNamespace = {
    compactLayout?: CompactLayoutNamespace;
    favorite?: FavoriteNamespace;
    initGalleryVideos?: (i18n: I18nService, config: AppConfig) => void;
    timelineScrubber?: TimelineScrubberNamespace;
    timelineStream?: TimelineStreamNamespace;
};

type FaceLocation = {
    top: number;
    right: number;
    bottom: number;
    left: number;
};

type MediaFacePerson = {
    id?: number;
    name: string;
};

type MediaFace = {
    id: number;
    location?: FaceLocation | null;
    people?: MediaFacePerson[];
};

type MediaTag = {
    tempId?: number;
    tag_name?: string;
    tag_value?: string;
    isNew?: boolean;
    modified?: boolean;
    markedForDeletion?: boolean;
    [key: string]: unknown;
};

type PhotoViewApi = {
    highlightFace(faceId: number): void;
    clearHighlights(): void;
    openFile(mediaItemId: number): void;
    openFolder(mediaItemId: number): void;
    reindex(mediaItemId: number): Promise<void>;
};

type PhotoTagsApi = {
    openEditModal(): void;
    addTagToList(): void;
    removeTagFromList(tempId: number): void;
    updateTagName(tempId: number, newName: string): void;
    updateTagValue(tempId: number, newValue: string): void;
};

type FaceReassignApi = Record<string, never>;

type ViewPhotoNamespace = {
    initPhotoView?: (
        faceData: MediaFace[] | null,
        i18n: I18nService,
        config: AppConfig,
    ) => PhotoViewApi;
    initPhotoTags?: (photoId: number, initialTags: MediaTag[], i18n: I18nService, config: AppConfig) => PhotoTagsApi;
    initFaceReassign?: (allPeople: MediaFacePerson[], i18n: I18nService, config: AppConfig) => FaceReassignApi;
    photoView?: PhotoViewApi;
    photoTags?: PhotoTagsApi;
    faceReassign?: FaceReassignApi;
};

type LocationMediaItem = {
    id: number;
    lat?: number;
    lon?: number;
    name?: string | null;
    location?: string | null;
    photo_path?: string | null;
    filename?: string;
    media_type?: string | null;
    shape?: 'portrait' | 'landscape' | 'square' | null;
    year?: number | null;
    month?: number | null;
    device?: string | null;
    favorite?: boolean;
    person_ids?: number[];
    genders?: number[];
    label_ids?: number[];
    tags?: { name: string; value: string | null }[];
};

type ClientFilterItem = LocationMediaItem;

/** One filter parameter, from the server's table (client_filter_config()). */
type ClientFilterParam = {
    param: string;
    key: string;
    kind: 'str' | 'int' | 'float' | 'flag' | 'int_list' | 'str_list';
    choices: Array<string | number> | null;
    default: string | number | null;
    /** Only qualifies another filter (a match type); never counted as applied. */
    modifier: boolean;
};

type ClientFilterInitOptions = {
    form: HTMLFormElement | null;
    config: ClientFilterConfig;
    distanceUnit?: string;
    onApply: (predicate: (item: ClientFilterItem) => boolean) => void;
    /** Exact media ids from the URL (no form control); dropped by the first Apply or Clear. */
    itemIds?: number[];
    /** Control key -> its parameter keys, for the Filters count. */
    controls?: Record<string, string[]> | null;
    /** The Filters toggle's count badge, kept in step with every apply. */
    countEl?: HTMLElement | null;
};

type ClientFilterConfig = {
    params: ClientFilterParam[];
    kilometers_per_unit: Record<string, number>;
};

/** The form read by the table; keys match the server's selections. */
type ClientFilterCriteria = {
    path: string | null;
    year: number | null;
    month: number | null;
    device: string | null;
    favorite: boolean;
    media_type: 'photo' | 'video' | null;
    shape: 'portrait' | 'landscape' | 'square' | null;
    person_ids: number[];
    person_match_type: string;
    gender: number | null;
    label_ids: number[];
    labels_match_type: string;
    tag_name: string | null;
    tag_value: string | null;
    location_names: string[];
    location_match_type: string;
    unnamed: boolean;
    proximity_lat: number | null;
    proximity_lon: number | null;
    proximity_distance: number | null;
    proximity_location: string | null;
};

type ClientFilterApi = {
    apply(): void;
    clear(): void;
    readCriteria(): ClientFilterCriteria;
};

type LocationMapApi = {
    map: unknown;
    vectorSource: unknown;
    selectedPhotoIds: Set<number>;
    updateSelectionPanel(): Promise<void>;
    setClientFilter(predicate: (item: ClientFilterItem) => boolean): void;
};

type LocationsNamespace = {
    initMap?: (
        locations: LocationMediaItem[],
        i18n: I18nService,
        config: AppConfig,
        options?: { nearbyRadiusKm?: number },
    ) => LocationMapApi;
    map?: LocationMapApi;
};

type TagsFilterApi = {
    loadTagValues(tagName: string, selectedValue?: string | null): Promise<void>;
};

type LabelsNamespace = {
    initLabelPage?: (i18n: I18nService, config: AppConfig) => void;
};

type FiltersNamespace = {
    initPhotoSearch?: (i18n: I18nService, config: AppConfig) => void;
    initConfig?: (i18n: I18nService, config: AppConfig) => void;
    initLocationAutocomplete?: (i18n: I18nService, config: AppConfig) => LocationAutocompleteApi | undefined;
    initTags?: (i18n: I18nService, config: AppConfig) => TagsFilterApi;
    tags?: TagsFilterApi;
    initClientFilter?: (opts: ClientFilterInitOptions) => ClientFilterApi | undefined;
    clientFilter?: ClientFilterApi;
    clientFilterCore?: {
        readCriteria(form: HTMLFormElement, config: ClientFilterConfig): ClientFilterCriteria;
        buildPredicate(
            criteria: ClientFilterCriteria,
            config: ClientFilterConfig,
            options?: { distanceUnit?: string, itemIds?: Set<number> | null },
        ): (item: ClientFilterItem) => boolean;
        countApplied(
            criteria: ClientFilterCriteria,
            config: ClientFilterConfig,
            controls: Record<string, string[]>,
            hasItemIds: boolean,
        ): number;
    };
};

type LocationAutocompleteResult = {
    name: string;
    lat: string;
    lon: string;
    source: 'photos' | 'openstreetmap' | string;
};

type LocationAutocompleteApi = {
    clearSuggestions(): void;
    fetchSuggestions(query: string): Promise<void>;
};

type IndexPhotosNamespace = {
    init?(opts: IndexPhotoOptions, i18n: I18nService, config: IndexPhotoConfig): IndexPhotosApi;
};

type UtilitiesNamespace = {
    initBase?: () => void;
    initRemoveDuplicates?: () => void;
    initNewAutomationKinds?: (modalElement: HTMLElement) => { update: () => void };
};

/** One file a source sync's Test would bring in (yaffo/lib/sync/preview.py RecordPreview). */
type SyncTestRecord = {
    filename: string;
    size: number | null;
    state: 'new' | 'imported' | 'in_library' | 'changed' | 'deleted_at_source';
    media_item_id: number | null;
};

type SyncTestSample = {
    filename: string;
    media_item_id: number | null;
    destination?: string | null;
};

/** One folder or album a remote option's picker lists (routes/utilities/sync_account.py). */
type SyncChoice = {
    id: string;
    label: string;
    has_children?: boolean;
    suggested?: boolean;
};

type SyncChoicesResponse = {
    items?: SyncChoice[];
    next_cursor?: string | null;
    error?: string;
};

type SyncDeviceStart = {
    handle?: string;
    user_code: string;
    verification_uri: string;
    interval: number;
    error?: string;
};

type SyncDevicePoll = {
    status: 'pending' | 'done' | 'failed';
    error?: string;
};

/** The sync Test payload (yaffo/lib/sync/preview.py SyncTestResult + problem_text). */
type SyncTestResult = {
    role: string;
    problem: string | null;
    problem_text: string | null;
    would_add: number;
    would_remove: number;
    unchanged: number;
    convert: number;
    unsupported: number;
    add_samples: SyncTestSample[];
    remove_samples: SyncTestSample[];
    records: SyncTestRecord[];
    more: boolean;
    detail: string | null;
    current_page: number;
    page_size: number;
    total_items: number;
    state_counts: Record<string, number>;
    source_total: number | null;
    pagination_html: string;
};

type SyncNamespace = {
    initSyncPage: (i18n: I18nService, config: AppConfig) => void;
    initRemoteOption: (root: HTMLElement, i18n: Pick<I18nService, 't'>) => void;
    initDeviceCode: (root: HTMLElement, i18n: Pick<I18nService, 't'>) => void;
    renderTestResult: (container: HTMLElement, result: SyncTestResult, i18n: Pick<I18nService, 't'>, config: AppConfig) => void;
    initServicePage: (slug: string, startStatus: string, i18n: Pick<I18nService, 't'>, config: AppConfig) => void;
};

type SettingsNamespace = {
    init?(initialMediaDirs: SettingsMediaDir[], i18n: I18nService, config: AppConfig): SettingsApi;
    instance?: SettingsApi;
};

type AutomationsNamespace = {
    initAutomationDelete?: (selectedName: string, i18n: I18nService) => void;
    initAutomationDetails?: () => void;
    initConfigPreviews?: (i18n: I18nService) => void;
    initAutomationRunNow?: (
        runUrl: string,
        config: AppConfig,
        defaultPath: string | null | undefined,
        i18n: I18nService,
    ) => void;
    initAutomationConfigure?: () => void;
    initAutomationTest?: (
        slug: string,
        config: AppConfig,
        defaultPath: string | null | undefined,
        i18n: I18nService,
    ) => void;
    initTriggerEditor?: (i18n?: I18nService, cronBuilder?: CronBuilderApi) => void;
    initAutomationChat?: (
        slug: string,
        startStatus: string,
        config: AppConfig,
        i18n: I18nService,
    ) => ChatDialogApi | null;
    automationChat?: ChatDialogApi | null;
};

type PageDetailApi = {
    confirmDelete(): Promise<void>;
};

type PageDesignGridApi = {
    grid: any;
    getVersionId: () => number;
};

type PagesNamespace = {
    initDetail?: (pageTitle: string, i18n: I18nService) => PageDetailApi;
    initWidgetApi?: (data?: WidgetData, state?: WidgetState, locale?: string) => WidgetApi;
    initWidgetBroker?: (pageId: number, getVersionId: () => number, config: AppConfig) => void;
    initPresentationGrid?: () => any;
    initDesignGrid?: (
        pageId: number,
        editVersionId: number,
        startStatus: string,
        config: AppConfig,
        i18n: I18nService,
    ) => PageDesignGridApi;
    detail?: PageDetailApi;
    grid?: PageDesignGridApi;
};

type WidgetData = Record<string, unknown>;
type WidgetState = Record<string, unknown>;
type WidgetQuery = Record<string, unknown>;
type WidgetPayload = unknown;

type WidgetApi = {
    data: WidgetData;
    state: WidgetState;
    locale: string;
    number(value: number, options?: Intl.NumberFormatOptions): string;
    percent(value: number, options?: Intl.NumberFormatOptions): string;
    date(value: string | number | Date, options?: Intl.DateTimeFormatOptions): string;
    relativeTime(value: number, unit: Intl.RelativeTimeFormatUnit, options?: Intl.RelativeTimeFormatOptions): string;
    list(values: Iterable<string>, options?: Intl.ListFormatOptions): string;
    query(query: WidgetQuery): Promise<unknown>;
    publish(topic: string, payload: WidgetPayload): void;
    subscribe(topic: string, handler: (payload: WidgetPayload) => void): void;
    saveState(newState: WidgetState): void;
    mediaUrl(id: string | number): string;
};

type WidgetMessage = {
    type?: string;
    requestId?: number;
    topic?: string;
    payload?: WidgetPayload;
    state?: WidgetState;
    query?: WidgetQuery;
    message?: string;
    data?: unknown;
    [key: string]: unknown;
};

type PeopleListApi = {
    openAddModal(): void;
    openEditModal(personId: number, personName: string, birthdate?: string, gender?: number | null): void;
    confirmDelete(personId: number, personName: string): Promise<void>;
};

type FacesAssignmentApi = {
    submitFaces(personId: string | number | null, faceStatus: string): Promise<void>;
    selectWholeCluster(on: boolean): void;
    randomSample(arr: FaceRecord[], n: number): FaceRecord[];
    getSelectedIds(): Set<number>;
    getShortcutPeople(): PersonShortcut[];
};

type FacesNamespace = {
    initFilters?: () => void;
    initAssignment?: (
        sampleSize: number,
        shortcutPeople: PersonShortcut[],
        allPeople: PersonShortcut[],
        shortcutPeopleCustomized: boolean,
        i18n: I18nService,
        config: AppConfig,
    ) => FacesAssignmentApi;
    assignment?: FacesAssignmentApi;
};

type PeopleFacesApi = {
    setAllSelected(selected: boolean): void;
};

type PeopleNamespace = {
    initFaces?: (i18n: I18nService, config: AppConfig) => PeopleFacesApi;
    faces?: PeopleFacesApi;
    initList?: (i18n: I18nService, config: AppConfig) => PeopleListApi;
    list?: PeopleListApi;
};

type ThemesPageApi = {
    confirmDelete(): Promise<void>;
};

type ThemesNamespace = {
    initPage?: (selectedLabel: string, config: AppConfig, i18n: I18nService) => ThemesPageApi;
    initChat?: (slug: string, startStatus: string, config: AppConfig, i18n: I18nService) => ChatDialogApi | null;
    page?: ThemesPageApi;
    chat?: ChatDialogApi | null;
};

type AssistantDocSource = {
    title: string;
    heading: string;
    url: string;
    scope: string;
};

type AssistantWebPermission = {
    id: number;
    domains: Record<string, string[]>;
    status: 'pending' | 'allowed' | 'denied' | 'partial';
    allowed: string[];
    denied: string[];
};

type AssistantAppLink = {
    title: string;
    url: string;
};

/** A link_to_file button: opens a file or folder on the user's computer. `target`
 *  holds only ids; the server looks up the path when it's clicked. */
type AssistantOpenLink = {
    title: string;
    show: 'file' | 'folder';
    target: Record<string, unknown>;
};

type AssistantConversationSummary = {
    id: number;
    title: string;
    status: string;
    updated_at: string | null;
    /** Change plans still waiting for Approve or Decline. */
    pending_plans?: number;
};

/** One step of a change plan (PlanStepView). The card words it from name, count
 *  and facts; `summary` is the server's English fallback. */
type AssistantPlanStep = {
    seq: number;
    name: string;
    summary: string;
    count: number;
    facts: {
        names?: string[];
        more?: number;
        album?: string | null;
        name?: string;
        new_album?: boolean;
        value?: unknown;
        person?: string | null;
        target?: string | null;
        faces?: number;
        automation?: string | null;
        read_only?: boolean;
    };
    risk: 'low' | 'medium' | 'high';
    reversible: boolean;
    state: 'pending' | 'done' | 'failed' | 'not_run' | 'undone';
    error: string | null;
    /** Background work: its Job id once the step ran, and the app page where it shows. */
    starts_job: boolean;
    job_id: string | null;
    job_page: string | null;
};

/** A change plan's card (PlanView), carried on the run_script tool event. */
type AssistantPlan = {
    id: number;
    status: 'PENDING' | 'APPROVED' | 'EXECUTED' | 'PARTIAL' | 'FAILED' | 'DECLINED' | 'EXPIRED' | 'UNDONE';
    risk: 'low' | 'medium' | 'high';
    count: number;
    reversible: boolean;
    /** Nothing in the plan changes the library (a scan). */
    read_only: boolean;
    confirm: 'type' | 'check' | null;
    steps: AssistantPlanStep[];
    error: string | null;
    created_at: string | null;
    expires_at: string | null;
    finished_at: string | null;
};

type AssistantPlanCardOptions = {
    i18n: I18nService;
    /** The recording script, offered under a multi-step card. */
    script?: string;
    /** Buttons stay off (a reply is being written, or an action is in flight). */
    busy?: boolean;
    onApprove(plan: AssistantPlan, confirmCount: number | null): void;
    onDecline(plan: AssistantPlan): void;
    onUndo(plan: AssistantPlan): void;
};

/** Why a reply hasn't started (the poll's `queue`); `message` is ready to show. */
type AssistantRunQueue = {
    state: 'waiting' | 'host_stopped';
    ahead: number;
    workers: number;
    busy: number;
    busy_with: string | null;
    wait_seconds: number | null;
    message: string;
};

type AssistantContext = {
    page?: string;
    job_id?: string;
    automation?: string;
    error_code?: string;
    error?: string;
};

type AssistantApi = {
    open(options?: { focus?: boolean }): void;
    close(): void;
    isOpen(): boolean;
    switchTo(conversationId: number | null, options?: { focus?: boolean }): void;
    refreshList(): Promise<void>;
    openWithContext(context: AssistantContext, message?: string): void;
};

type AssistantNamespace = {
    init?: (i18n: I18nService, config: AppConfig) => AssistantApi | null;
    instance?: AssistantApi | null;
    initSettings?: (i18n: I18nService) => void;
    renderPlanCard?: (plan: AssistantPlan, options: AssistantPlanCardOptions) => HTMLElement;
};

type SearchableSelectConstructor = {
    new(selectElement: HTMLSelectElement): unknown;
    i18n: Pick<I18nService, 't'>;
    initAll(): void;
    init(selectElement: HTMLSelectElement): void;
};

type AppInitCompleteDetail = {
    app: PhotoOrganizerApp;
    PHOTO_ORGANIZER: PhotoOrganizerApp;
};

type PhotoOrganizerApp = {
    domReady?: Promise<void>;
    i18nReady: Promise<I18nService>;
    appReady?: Promise<PhotoOrganizerApp>;
    i18n: I18nService;
    COMPONENTS: PhotoOrganizerComponents;
    utils?: UtilsNamespace;
    filters?: FiltersNamespace;
    labels?: LabelsNamespace;
    media?: MediaNamespace;
    VIEW_PHOTO?: ViewPhotoNamespace;
    indexPhotos?: IndexPhotosNamespace;
    faces?: FacesNamespace;
    locations?: LocationsNamespace;
    pages?: PagesNamespace;
    people?: PeopleNamespace;
    settings?: SettingsNamespace;
    automations?: AutomationsNamespace;
    themes?: ThemesNamespace;
    utilities?: UtilitiesNamespace;
    sync?: SyncNamespace;
    assistant?: AssistantNamespace;
    confirmDialog: ConfirmDialogApi;
    pickFolder: PickFolderApi;
    widgetErrors?: Record<string, string[]>;
    initI18n?: (config: I18nConfig) => Promise<I18nService>;
    initApp?: () => Promise<PhotoOrganizerApp>;
    closeAlert?: (button: Element | null) => void;
};

interface Window {
    APP_CONFIG: AppConfig;
    PHOTO_ORGANIZER: PhotoOrganizerApp;
    notification: NotificationApi;
    showNotification?: (message: string, type?: NotificationType, duration?: number) => void;
    closeAlert?: (button: Element | null) => void;
    togglePanel?: (panelId: string) => void;
    i18next: I18nextLike;
    yaffo?: WidgetApi;
    SearchableSelect?: SearchableSelectConstructor;
    toggleMultiSelect?: (header: Element) => void;
    updateMultiSelectText?: (checkbox: HTMLInputElement) => void;
    filterMultiSelectOptions?: (input: HTMLInputElement) => void;
    initSearchableMultiSelects?: () => void;
}

type CronChangeDetail = {
    cron: string;
    valid: boolean | null;
};

interface DocumentEventMap {
    'yaffo:app-init-complete': CustomEvent<AppInitCompleteDetail>;
    'cron:change': CustomEvent<CronChangeDetail>;
}

declare const ol: any;

// Vendored gridstack; its full surface is not modelled here.
declare const GridStack: any;

interface HTMLElement {
    intlDateInput?: IntlDateInputControl;
}
