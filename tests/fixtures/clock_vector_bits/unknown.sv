// #661: a clock pin on a bit that is not known. The net stays one clock, with a warning.
module picked(input logic [1:0] ck, input logic s, d, output logic b);
  logic a;
  always_ff @(posedge ck[s]) a <= d;
  always_ff @(posedge ck[1]) b <= a;
endmodule

module either_term(input logic clk, d, input logic [1:0] en, output logic b);
  logic [1:0] gck;
  logic a;
  assign gck[0] = clk & en[0];
  assign gck[1] = clk & en[1];
  always_ff @(posedge gck[0]) a <= d;
  always_ff @(posedge gck[1]) b <= a;
endmodule
