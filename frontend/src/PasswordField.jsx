import { useState } from "react";
import { Eye, EyeOff } from "lucide-react";

export default function PasswordField({ className = "", ...inputProps }) {
  const [isVisible, setIsVisible] = useState(false);
  const inputId = inputProps.id;
  const label = isVisible ? "Hide password" : "Show password";

  return (
    <span className="password-field">
      <input
        {...inputProps}
        className={`password-field__input ${className}`.trim()}
        type={isVisible ? "text" : "password"}
      />
      <button
        type="button"
        className="password-field__toggle"
        aria-label={label}
        aria-controls={inputId}
        aria-pressed={isVisible}
        onClick={() => setIsVisible((visible) => !visible)}
      >
        {isVisible ? <EyeOff size={18} aria-hidden="true" /> : <Eye size={18} aria-hidden="true" />}
      </button>
    </span>
  );
}
