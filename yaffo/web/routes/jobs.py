from flask import render_template, Flask, jsonify, request, make_response
from yaffo.lib.db import db
from yaffo.lib.db.models import Job, JOB_STATUS_COMPLETED, JOB_STATUS_FAILED, JOB_STATUS_CANCELLED, JOB_STATUS_PENDING, JOB_STATUS_RUNNING, JobResult
import json

from yaffo.web.routes.utilities.run_history import pipeline_job_ids, run_views
from yaffo.web.helpers.request_helpers import parse_boolean_from_form


# Longest page path a job card passes back for "Ask Yaffo" (the assistant caps it too).
HELP_PAGE_MAX_LENGTH = 200


def _help_page(value: object) -> str | None:
    """The page a job card is shown on, as its refresh or Cancel request passes it
    back: an app path (/…), or None for anything else."""
    if not isinstance(value, str) or not value.startswith("/") or value.startswith("//"):
        return None
    if len(value) > HELP_PAGE_MAX_LENGTH or any(ch.isspace() for ch in value):
        return None
    return value


def init_jobs_routes(app: Flask):
    @app.route("/jobs/section", methods=["GET"])
    def jobs_section():
        """Generic route to render job section for any job type"""
        job_name = request.args.get('job_name')
        has_results = request.args.get('has_results', 'false').lower() == 'true'

        if not job_name:
            return "Job name is required", 400

        active_jobs = db.session.query(Job).filter(
            Job.name == job_name,
            Job.status.in_([JOB_STATUS_PENDING, JOB_STATUS_RUNNING, JOB_STATUS_COMPLETED])
        ).all()

        return render_template(
            "fragments/job_section_fragment.html",
            # The job card reads view properties (has_results, results_route), like the
            # Index Photos and Remove Duplicates pages' cards.
            active_jobs=[job.to_dict_with_view_props(has_results=has_results) for job in active_jobs],
            show_cancel=True,
        )

    @app.route("/jobs/<job_id>/status", methods=["GET"])
    def job_status(job_id: str):
        """Get job status as JSON"""
        job = db.session.query(Job).filter_by(id=job_id).first()
        if not job:
            return jsonify({'error': 'Job not found'}), 404
        job_completed = job.task_count == (job.completed_count + job.error_count + job.cancelled_count)
        if job_completed:
            job.status = JOB_STATUS_COMPLETED
            db.session.commit()

        return jsonify(job.to_dict())

    @app.route("/jobs/<job_id>/fragment", methods=["GET"])
    def job_fragment(job_id: str):
        """Returns HTML fragment for a single job card - used by htmx polling"""
        job = db.session.query(Job).filter_by(id=job_id).first()
        if not job:
            return "", 404

        # Calculate progress
        total_count = job.completed_count + job.error_count + job.cancelled_count
        progress = (total_count / job.task_count * 100) if job.task_count > 0 else 0

        # Determine if job is finished (stop polling)
        is_finished = job.status in [JOB_STATUS_COMPLETED, JOB_STATUS_FAILED, JOB_STATUS_CANCELLED]

        # Get has_results from query parameter (defaults to False)
        has_results = request.args.get('has_results', '0') == '1'
        results_route = request.args.get('results_route')
        # dismiss=0: the page keeps finished runs as history, so no Dismiss (it deletes).
        show_dismiss = request.args.get('dismiss', '1') != '0'

        return render_template(
            "fragments/job_status_fragment.html",
            job=job,
            progress=progress,
            total_count=total_count,
            is_finished=is_finished,
            has_results=has_results,
            results_route=results_route,
            show_cancel=True,
            show_dismiss=show_dismiss,
            help_page=_help_page(request.args.get('page')),
        )

    @app.route("/jobs/<job_id>/cancel", methods=["POST"])
    def job_cancel(job_id: str):
        """Cancel a running job - returns updated fragment"""
        job = db.session.query(Job).filter_by(id=job_id).first()
        if not job:
            return "", 404

        if job.status in [JOB_STATUS_PENDING, JOB_STATUS_RUNNING]:
            job.status = JOB_STATUS_CANCELLED
            db.session.commit()

            # Return updated fragment
            total_count = job.completed_count + job.error_count + job.cancelled_count
            progress = (total_count / job.task_count * 100) if job.task_count > 0 else 0
            is_finished = True

            # Get has_results from request (htmx sends it via hx-vals)
            has_results = request.form.get('has_results', 'false').lower() == 'true'
            show_dismiss = parse_boolean_from_form(request, "dismiss", True)

            return render_template(
                "fragments/job_status_fragment.html",
                job=job,
                progress=progress,
                total_count=total_count,
                is_finished=is_finished,
                has_results=has_results,
                show_cancel=True,
                show_dismiss=show_dismiss,
                help_page=_help_page(request.form.get('page')),
            )

        return "", 400

    @app.route("/jobs/<job_id>/cancel-run", methods=["POST"])
    def run_cancel(job_id: str):
        """Cancel a pending or running job from its run-history row; returns the row.
        A file sync's row cancels the import and index Jobs it started (the sync's
        own Job is already closed by then). Finished jobs are left alone."""
        job = db.session.get(Job, job_id)
        if not job:
            return "", 404
        targets = [job] + [linked for linked in (db.session.get(Job, i) for i in pipeline_job_ids(job)) if linked]
        for target in targets:
            if target.status in [JOB_STATUS_PENDING, JOB_STATUS_RUNNING]:
                target.status = JOB_STATUS_CANCELLED
        db.session.commit()
        return render_template(
            "fragments/run_history_row_fragment.html",
            run=run_views(db.session, [job])[0],
            help_page=_help_page(request.form.get("page")),
            show_label=parse_boolean_from_form(request, "show_label", False),
        )

    @app.route("/jobs/<job_id>/delete", methods=["POST"])
    def job_delete(job_id: str):
        """Delete a finished job - removes card and section if last job"""
        job = db.session.query(Job).filter_by(id=job_id).first()
        if not job:
            return "", 404
        has_results = parse_boolean_from_form(request, "has_results", False)
        job_name = job.name

        JobResult.query.filter(JobResult.job_id == job_id).delete()
        db.session.delete(job)
        db.session.commit()

        remaining_jobs = db.session.query(Job).filter(
            Job.name == job_name,
            Job.status.in_([JOB_STATUS_PENDING, JOB_STATUS_RUNNING, JOB_STATUS_COMPLETED] if has_results else [JOB_STATUS_PENDING, JOB_STATUS_RUNNING])
        ).count()
        # Return empty to remove element from DOM with notification trigger
        if remaining_jobs == 0:
            html = '<div id="job-progress-section" hx-swap-oob="delete"></div>'
        else:
            html = ''

        response = make_response(html, 200)
        response.headers['HX-Trigger'] = json.dumps({
            'showNotification': {
                'message': 'Job deleted',
                'type': 'success'
            }
        })
        return response