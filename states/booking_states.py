from aiogram.fsm.state import StatesGroup, State

class Booking(StatesGroup):
    choose_service = State()
    choose_date = State()
    choose_time = State()
    enter_custom_date = State()
    enter_name = State()
    enter_phone = State()
    confirm = State()


class ProfileMove(StatesGroup):
    choose_date = State()
    choose_time = State()
