from django.shortcuts import render
from django.http import HttpResponseBadRequest, HttpResponseRedirect
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.db import transaction
from .models import Choice, Course, Enrollment, Question, Submission
from django.contrib.auth.models import User
from django.shortcuts import get_object_or_404, render, redirect
from django.urls import reverse
from django.views import generic
from django.contrib.auth import login, logout, authenticate
import logging
# Get an instance of a logger
logger = logging.getLogger(__name__)
# Create your views here.


def registration_request(request):
    context = {}
    if request.method == 'GET':
        return render(request, 'onlinecourse/user_registration_bootstrap.html', context)
    elif request.method == 'POST':
        # Check if user exists
        username = request.POST['username']
        password = request.POST['psw']
        first_name = request.POST['firstname']
        last_name = request.POST['lastname']
        user_exist = False
        try:
            User.objects.get(username=username)
            user_exist = True
        except:
            logger.error("New user")
        if not user_exist:
            user = User.objects.create_user(username=username, first_name=first_name, last_name=last_name,
                                            password=password)
            login(request, user)
            return redirect("onlinecourse:index")
        else:
            context['message'] = "User already exists."
            return render(request, 'onlinecourse/user_registration_bootstrap.html', context)


def login_request(request):
    context = {}
    if request.method == "POST":
        username = request.POST['username']
        password = request.POST['psw']
        user = authenticate(username=username, password=password)
        if user is not None:
            login(request, user)
            return redirect('onlinecourse:index')
        else:
            context['message'] = "Invalid username or password."
            return render(request, 'onlinecourse/user_login_bootstrap.html', context)
    else:
        return render(request, 'onlinecourse/user_login_bootstrap.html', context)


def logout_request(request):
    logout(request)
    return redirect('onlinecourse:index')


def check_if_enrolled(user, course):
    is_enrolled = False
    if user.id is not None:
        # Check if user enrolled
        num_results = Enrollment.objects.filter(user=user, course=course).count()
        if num_results > 0:
            is_enrolled = True
    return is_enrolled


# CourseListView
class CourseListView(generic.ListView):
    template_name = 'onlinecourse/course_list_bootstrap.html'
    context_object_name = 'course_list'

    def get_queryset(self):
        user = self.request.user
        courses = Course.objects.order_by('-total_enrollment')[:10]
        for course in courses:
            if user.is_authenticated:
                course.is_enrolled = check_if_enrolled(user, course)
        return courses


class CourseDetailView(generic.DetailView):
    model = Course
    template_name = 'onlinecourse/course_details_bootstrap.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["is_enrolled"] = self.request.user.is_authenticated and check_if_enrolled(
            self.request.user, self.object
        )
        return context


@login_required
@require_POST
def enroll(request, course_id):
    course = get_object_or_404(Course, pk=course_id)
    user = request.user

    is_enrolled = check_if_enrolled(user, course)
    if not is_enrolled and user.is_authenticated:
        # Create an enrollment
        Enrollment.objects.create(user=user, course=course, mode='honor')
        course.total_enrollment += 1
        course.save()

    return HttpResponseRedirect(reverse(viewname='onlinecourse:course_details', args=(course.id,)))


@login_required
@require_POST
def submit(request, course_id):
    """Save one attempt for the current learner, rejecting cross-course answers."""
    course = get_object_or_404(Course, pk=course_id)
    enrollment = get_object_or_404(Enrollment, user=request.user, course=course)
    questions = list(Question.objects.filter(course=course))
    question_ids = {question.id for question in questions}
    submitted_by_question = {}
    individually_named_choices = set()

    for key in request.POST:
        if key.startswith("choice_"):
            choice_token = key[len("choice_"):]
            if not choice_token.isdigit():
                return HttpResponseBadRequest("Invalid answer in exam submission.")
            choice_id = int(choice_token)
            try:
                values = [int(value) for value in request.POST.getlist(key)]
            except (TypeError, ValueError):
                return HttpResponseBadRequest("Invalid answer in exam submission.")
            if any(value != choice_id for value in values):
                return HttpResponseBadRequest("Invalid answer in exam submission.")
            individually_named_choices.update(values)
            continue
        if not key.startswith("choice"):
            continue
        question_token = key[len("choice"):]
        if not question_token.isdigit() or int(question_token) not in question_ids:
            return HttpResponseBadRequest("Invalid question in exam submission.")
        question_id = int(question_token)
        try:
            choice_ids = [int(value) for value in request.POST.getlist(key)]
        except (TypeError, ValueError):
            return HttpResponseBadRequest("Invalid answer in exam submission.")
        submitted_by_question.setdefault(question_id, []).extend(choice_ids)

    requested_ids = individually_named_choices | {
        choice_id
        for values in submitted_by_question.values()
        for choice_id in values
    }
    valid_choices = Choice.objects.filter(
        id__in=requested_ids,
        question__course=course,
    ).in_bulk()
    # A choice must belong to the exact question whose form field carried it.
    for question_id, choice_ids in submitted_by_question.items():
        if any(
            choice_id not in valid_choices
            or valid_choices[choice_id].question_id != question_id
            for choice_id in choice_ids
        ):
            return HttpResponseBadRequest("An answer does not belong to this course question.")
    if any(choice_id not in valid_choices for choice_id in individually_named_choices):
        return HttpResponseBadRequest("An answer does not belong to this course.")

    with transaction.atomic():
        submission = Submission.objects.create(enrollment=enrollment)
        if requested_ids:
            submission.choices.set(valid_choices.values())

    return redirect(
        "onlinecourse:show_exam_result",
        course_id=course.id,
        submission_id=submission.id,
    )


# An example method to collect the selected choices from the exam form from the request object
def extract_answers(request):
   """Return all checkbox values from the exam form (useful for grading/debugging)."""
   submitted_answers = []
   for key in request.POST:
       if key.startswith('choice'):
           for value in request.POST.getlist(key):
               try:
                   submitted_answers.append(int(value))
               except (TypeError, ValueError):
                   continue
   return submitted_answers


@login_required
def show_exam_result(request, course_id, submission_id):
    """Show results only to the learner who owns this course submission."""
    course = get_object_or_404(Course, pk=course_id)
    submission = get_object_or_404(
        Submission,
        pk=submission_id,
        enrollment__user=request.user,
        enrollment__course=course,
    )

    question_results = []
    total_grade = 0.0
    score = 0.0
    for question in Question.objects.filter(course=course):
        correct_choices = list(question.choice_set.filter(is_correct=True))
        selected_choices = list(submission.choices.filter(question=question))
        correct_ids = {choice.id for choice in correct_choices}
        selected_ids = {choice.id for choice in selected_choices}
        is_correct = bool(correct_ids) and selected_ids == correct_ids
        total_grade += question.grade
        earned_grade = question.grade if is_correct else 0.0
        score += earned_grade
        choice_feedback = []
        for choice in question.choice_set.all():
            if choice.is_correct and choice.id in selected_ids:
                status = "correct_selected"
                message = "Correct answer selected"
            elif choice.is_correct:
                status = "correct_missed"
                message = "Correct answer not selected"
            elif choice.id in selected_ids:
                status = "incorrect_selected"
                message = "Incorrect answer selected"
            else:
                status = "not_selected"
                message = "Not selected"
            choice_feedback.append({"choice": choice, "status": status, "message": message})
        question_results.append({
            "question": question,
            "selected_choices": selected_choices,
            "correct_choices": correct_choices,
            "is_correct": is_correct,
            "earned_grade": earned_grade,
            "choice_feedback": choice_feedback,
        })

    score = round(score, 2)
    total_grade = round(total_grade, 2)
    percentage = round((score / total_grade) * 100, 2) if total_grade else 0
    passed = percentage >= 80
    return render(request, "onlinecourse/exam_result_bootstrap.html", {
        "course": course,
        "submission": submission,
        "question_results": question_results,
        "score": score,
        "total_grade": total_grade,
        "percentage": percentage,
        "passed": passed,
    })

