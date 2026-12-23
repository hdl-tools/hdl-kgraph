-- #418: a VHDL twin of flat.sv (and of sdc_flattened_folded_reg): the leaves
-- of a hierarchy (u_top/u_sync), a generate loop (gen_blk(0..1).u_sync), an
-- if-generate (gen_if.u_gi) and the two readings of u_x_y_z.
library ieee; use ieee.std_logic_1164.all;
entity msync is port (clk, d : in std_logic; q : out std_logic); end entity;
architecture rtl of msync is begin
  msync_ff : process (clk) begin if rising_edge(clk) then q <= d; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity gsync is port (clk, d : in std_logic; q : out std_logic); end entity;
architecture rtl of gsync is begin
  gsync_ff : process (clk) begin if rising_edge(clk) then q <= d; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity isync is port (clk, d : in std_logic; q : out std_logic); end entity;
architecture rtl of isync is begin
  isync_ff : process (clk) begin if rising_edge(clk) then q <= d; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity mid is port (clk, d : in std_logic; q : out std_logic); end entity;
architecture rtl of mid is begin
  U_Sync : entity work.msync port map (clk => clk, d => d, q => q);
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity xa is port (clk, d : in std_logic; q : out std_logic); end entity;
architecture rtl of xa is begin
  y_z : entity work.isync port map (clk => clk, d => d, q => q);
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity xb is port (clk, d : in std_logic; q : out std_logic); end entity;
architecture rtl of xb is begin
  z : entity work.isync port map (clk => clk, d => d, q => q);
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity top is
  port (clk_a, clk_b, d : in std_logic; q1, qi, qx, qy : out std_logic;
        qg : out std_logic_vector(1 downto 0));
end entity;
architecture rtl of top is
  signal a1, ag, ai, ax, ay : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then
      a1 <= d; ai <= not d; ax <= d; ay <= d; ag <= d;
    end if;
  end process;
  U_Top : entity work.mid port map (clk => clk_b, d => a1, q => q1);
  Gen_Blk : for i in 0 to 1 generate
    u_sync : entity work.gsync port map (clk => clk_b, d => ag, q => qg(i));
  end generate;
  gen_if : if true generate
    u_gi : entity work.isync port map (clk => clk_b, d => ai, q => qi);
  end generate;
  u_x : entity work.xa port map (clk => clk_b, d => ax, q => qx);
  u_x_y : entity work.xb port map (clk => clk_b, d => ay, q => qy);
end architecture;
