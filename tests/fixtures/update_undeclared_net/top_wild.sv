// `.*` binds the undeclared `a`.
module top(output logic y);
  leaf u(.*);
endmodule
