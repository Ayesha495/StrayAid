import { fireEvent, screen } from "@testing-library/react";
import { AnimalProfileForm } from "../AnimalForms";
import { renderPage } from "../../test/render";
import type { Case } from "../../types/platform";

const rescuedDog = { id: 21, status: "rescued", species: "", reports: [{ ai_animal_label: "dog" }] } as unknown as Case;

describe("Animal profile form", () => {
  it("offers the dog vaccines when the species came from the report photo", () => {
    renderPage(<AnimalProfileForm cases={[rescuedDog]} initialCase="21" onClose={() => {}} onSaved={() => {}} />);
    expect(screen.getByText("detected from the report photo")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Vaccinated"));
    expect(screen.getByRole("button", { name: /DHPP/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Leptospirosis/ })).toBeInTheDocument();
  });
});
