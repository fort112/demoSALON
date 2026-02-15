from aiogram.fsm.state import StatesGroup, State

class AddService(StatesGroup):
    name = State()
    category = State()
    price = State()
    duration = State()
    description = State()

class ServiceEdit(StatesGroup):
    waiting_value = State()

class PortfolioAdd(StatesGroup):
    waiting_photo = State()
    waiting_category = State()
    waiting_caption = State()


class Broadcast(StatesGroup):
    choosing_type = State()
    waiting_content = State()
    waiting_text = State()
    confirm = State()


class MasterLocation(StatesGroup):
    address = State()
    map_url = State()
    geo = State()

class ScheduleBase(StatesGroup):
    waiting_value = State()
