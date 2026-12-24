// A reset that a register of ca drives and a flop of cb takes, through a task or
// function that both branches of an `ifdef declare (#575).
module by_task(input logic ca, cb, d, output logic q);
  logic r_n;
`ifdef FPGA
  task release_reset();
  endtask
`else
  task release_reset();
    r_n <= d;
  endtask
`endif
  always_ff @(posedge ca) release_reset();
  always_ff @(posedge cb or negedge r_n)
    if (!r_n) q <= 1'b0;
    else q <= 1'b1;
endmodule

module by_task_skipped(input logic ca, cb, d, output logic q);
  logic r_n;
`ifdef FPGA
  task release_reset();
    r_n <= d;
  endtask
`else
  task release_reset();
  endtask
`endif
  always_ff @(posedge ca) release_reset();
  always_ff @(posedge cb or negedge r_n)
    if (!r_n) q <= 1'b0;
    else q <= 1'b1;
endmodule

module by_function(input logic ca, cb, d, output logic q);
  logic a_q, r_n;
`ifdef FPGA
  function logic gated(input logic x);
    return x;
  endfunction
`else
  function logic gated(input logic x);
    return x & a_q;
  endfunction
`endif
  always_ff @(posedge ca) a_q <= d;
  assign r_n = gated(d);
  always_ff @(posedge cb or negedge r_n)
    if (!r_n) q <= 1'b0;
    else q <= 1'b1;
endmodule
