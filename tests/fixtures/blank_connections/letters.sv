// #508: one-letter names and digits behind a leading blank. The grammar reads
// them as symbols of a UDP table, and an "f(" as one with an open bracket.
module cap(input logic en, input logic d, input logic clk, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic b, input logic d, output logic [4:0] q);
  logic x;
  function automatic logic f(input logic i, input logic j);
    return i & j;
  endfunction
  always_ff @(posedge clk_a) x <= d;
  cap u_gap(, x, , q[0]);
  cap u_cap(, x, b, q[1]);
  cap u_bit(, 1, b, q[2]), u_call(, f(x, d), b, q[3]);
  cap u_end(, x);
endmodule
