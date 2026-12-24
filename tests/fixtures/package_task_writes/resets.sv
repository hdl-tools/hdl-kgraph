// #576: a reset that a call of a task in pkg.sv drives on ca, and a flop of cb takes.
module rst_by_return(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic m;
  always_ff @(posedge ca) returns(m, d);
  always_ff @(posedge cb or negedge m)
    if (!m) q <= 1'b0;
    else q <= 1'b1;
endmodule

module rst_by_skipped_return(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic m;
  always_ff @(posedge ca) skipped_return(m, d);
  always_ff @(posedge cb or negedge m)
    if (!m) q <= 1'b0;
    else q <= 1'b1;
endmodule

module rst_by_comb(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic m;
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_comb put(m, a_q);
  always_ff @(posedge cb or negedge m)
    if (!m) q <= 1'b0;
    else q <= 1'b1;
endmodule

module rst_by_expression(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic m;
  always_ff @(posedge ca) plain(m, d & en);
  always_ff @(posedge cb or negedge m)
    if (!m) q <= 1'b0;
    else q <= 1'b1;
endmodule
