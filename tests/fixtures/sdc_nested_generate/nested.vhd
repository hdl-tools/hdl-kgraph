-- #371: if-generate and case-generate nested inside a for-generate (VHDL).
library ieee; use ieee.std_logic_1164.all;
entity sync_n is port (clk, d : in std_logic; q : out std_logic); end entity;
architecture rtl_n of sync_n is begin
  process (clk) begin if rising_edge(clk) then q <= d; end if; end process;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity sync_e is port (clk, d : in std_logic; q : out std_logic); end entity;
architecture rtl_e of sync_e is begin
  process (clk) begin if rising_edge(clk) then q <= d; end if; end process;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity sync_c is port (clk, d : in std_logic; q : out std_logic); end entity;
architecture rtl_c of sync_c is begin
  process (clk) begin if rising_edge(clk) then q <= d; end if; end process;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity sync_u is port (clk, d : in std_logic; q : out std_logic); end entity;
architecture rtl_u of sync_u is begin
  process (clk) begin if rising_edge(clk) then q <= d; end if; end process;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity top is
  generic (UNK : integer);
  port (
    clk_a, clk_b, d : in std_logic;
    q  : out std_logic_vector(1 downto 0);
    qe : out std_logic_vector(1 downto 0);
    qc : out std_logic_vector(2 downto 0);
    qu : out std_logic_vector(1 downto 0)
  );
end entity;
architecture rtl of top is
  signal a_q : std_logic;
begin
  process (clk_a) begin if rising_edge(clk_a) then a_q <= d; end if; end process;
  outer : for j in 0 to 1 generate
    inner : if j = 0 generate       -- exists for j = 0 only
      u_sn : entity work.sync_n port map (clk => clk_b, d => a_q, q => q(j));
    else generate                   -- exists for j = 1 only
      u_se : entity work.sync_e port map (clk => clk_b, d => a_q, q => qe(j));
    end generate;
    unk_if : if j = UNK generate    -- unknown condition: stays undecided
      u_su : entity work.sync_u port map (clk => clk_b, d => a_q, q => qu(j));
    end generate;
  end generate;
  couter : for k in 0 to 2 generate
    cg : case k generate
      when 0 | 2 =>                 -- exists for k = 0 and k = 2 only
        u_sc : entity work.sync_c port map (clk => clk_b, d => a_q, q => qc(k));
      when others =>
    end generate;
  end generate;
end architecture;
