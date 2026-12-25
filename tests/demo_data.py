"""A realistic student for page tests and for trying the app: python3 tests/demo_data.py demo.db"""
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rams.db import init_db
from rams.services import availability, opportunities, planning, tasks, teams
from rams.services.profile import save_profile
from rams.timeutil import today_local


def fill(db=None):
    init_db(db_path=db)

    def day(n):
        return (today_local() + timedelta(days=n)).isoformat()
    save_profile({"name": "Asha Rao", "experience": "Built a Flask app that tracks library books, used by my hostel. Finalist in a college data quiz.", "education": "BTech, 2nd year", "location": "India", "skills": "Python, SQL, learning React", "interests": "AI, health, climate"}, db_path=db)
    for name, days, start, end, kind in [
        ("Sleep", "everyday", "23:30", "07:00", "sleep"), ("Lectures", "weekdays", "09:00", "13:00", "class"),
        ("Physics lab", "Tuesday, Thursday", "14:00", "16:00", "class"), ("Gym", "Monday, Wednesday, Friday", "17:30", "18:30", "gym"),
    ]:
        availability.create_recurring_schedule(name, days, start, end, kind, db_path=db)
    availability.create_one_time_commitment("Dentist", day(2), "16:30", "17:15", db_path=db)
    for title, due, priority, minutes in [
        ("Linear algebra problem set", day(1), "high", 180), ("Read operating systems chapter 4", day(0), "medium", 60),
        ("Database project report", day(5), "high", 420), ("Email project mentor", day(-1), "medium", 30),
        ("Physics lab write-up", day(3), "medium", 120), ("Update CV", None, "low", 60), ("Statistics mini project", day(12), "medium", 300),
    ]:
        tasks.create_task(title, due_at=due, priority=priority, estimated_minutes=minutes, db_path=db)
    tasks.complete_task(tasks.create_task("Register for exams", due_at=day(-3), db_path=db)["id"], db_path=db)
    opportunities.save_opportunity({
        "title": "Health AI Hackathon", "opportunity_type": "hackathon", "platform": "Devpost", "source_url": "https://health-ai-demo.devpost.com/",
        "registration_deadline": day(9), "submission_deadline": day(16), "is_online": True, "themes": "AI, health, accessibility",
        "eligible_education_levels": "Undergraduate students", "required_skills": "Python, React", "organizer": "Example Labs",
        "prize_information": "$5,000 in prizes", "source_trust": "official"}, db_path=db)
    opportunities.save_opportunity({
        "title": "Python Developer Internship", "opportunity_type": "internship", "platform": "Unstop", "organizer": "Example Labs",
        "source_url": "https://unstop.com/internships/python-developer-demo-1", "registration_deadline": day(8), "is_online": True, "location": "Online",
        "work_mode": "remote", "commitment": "part_time", "stipend": "₹10,000 a month", "duration": "3 months", "weekly_hours": 15,
        "eligible_education_levels": "Undergraduate", "required_skills": "Python, SQL", "source_trust": "official"}, db_path=db)
    opportunities.save_opportunity({
        "title": "FinTech Sprint", "opportunity_type": "hackathon", "platform": "Unstop", "source_url": "https://unstop.com/hackathons/fintech-sprint-demo",
        "registration_deadline": day(2), "event_end_date": day(4), "is_online": False, "location": "Mumbai",
        "eligible_education_levels": "Postgraduate students only", "required_skills": "Java, Kotlin"}, db_path=db)
    opportunities.save_opportunity({
        "title": "Climate Data Challenge", "opportunity_type": "innovation_challenge", "platform": "Devpost",
        "source_url": "https://climate-demo.devpost.com/", "is_online": True}, db_path=db)
    planning.activate_plan(planning.generate_weekly_plan("this week", db_path=db)["plan_id"], db_path=db)
    team = teams.create_team("Health AI team", db_path=db)["id"]
    me = teams.add_member(team, "Me", "Backend", "python, sql", 8, True, db_path=db)["id"]
    asha = teams.add_member(team, "Asha", "Design", "figma, design", 6, db_path=db)["id"]
    teams.add_availability(asha, "weekdays", "18:00", "21:00", db_path=db)
    api = teams.add_task(team, "Build the API", 360, day(8), me, db_path=db)["id"]
    teams.add_task(team, "Design the screens", 240, day(6), None, db_path=db)
    teams.add_task(team, "Record the demo", 120, day(14), None, api, db_path=db)


if __name__ == "__main__":
    fill(sys.argv[1])
