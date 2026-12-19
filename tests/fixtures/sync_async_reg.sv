// #190: ASYNC_REG-attributed synchronizers.
//  * u_ok: a clean 2-FF chain — recognized from structure (the attribute is
//    corroboration only).
//  * the fan-out case: the attributed first stage feeds two second stages,
//    which structure cannot call a synchronizer; the attribute makes it an
//    attribute-evidence n_flop capped at 0.6.
module sync_async_reg_top (
    input  logic clk_a,
    input  logic clk_b,
    input  logic d,
    output logic q_ok,
    output logic q_x,
    output logic q_y
);
  logic a_ok_q, a_fan_q;
  always_ff @(posedge clk_a) begin
    a_ok_q  <= d;
    a_fan_q <= d;
  end

  (* ASYNC_REG = "TRUE" *) logic ok_m, ok_s;
  always_ff @(posedge clk_b) begin
    ok_m <= a_ok_q;
    ok_s <= ok_m;
  end
  assign q_ok = ok_s;

  (* ASYNC_REG = "TRUE" *) logic fan_m;
  logic fan_x, fan_y;
  always_ff @(posedge clk_b) fan_m <= a_fan_q;
  always_ff @(posedge clk_b) fan_x <= fan_m;
  always_ff @(posedge clk_b) fan_y <= fan_m;
  assign q_x = fan_x;
  assign q_y = fan_y;
endmodule
