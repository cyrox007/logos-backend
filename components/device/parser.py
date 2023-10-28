from user_agents import parse


def user_device_parser(user_agent: str|None) -> dict|None:
    if user_agent is None:
        return None
    
    user_agent = parse(user_agent)  

    return {
        "Device": {
            "device": user_agent.device.family if user_agent.is_pc is False else "PC", 
            "brand": user_agent.device.brand if user_agent.is_pc is False else "Other", 
            "model": user_agent.device.model if user_agent.is_pc is False else "Other"
        },
        "OS": {
            "family": user_agent.os.family, 
            "version": user_agent.os.version_string
        },
        "Browser": {
            "family": user_agent.browser.family, 
            "version": user_agent.browser.version_string
        }
    }